"""Generalization eval: run the shipped upload pipeline on unseen public tenders and score
★/▲ clause recall, flag accuracy, page binding, OCR doubt rate and wall time.

Inputs (all under research/generalization/):
  manifest.json            [{id, title, region, category, file_url, sha256, local_file, scanned}]
  annotations/<id>.json    {tech_pages, printed_offset, method, clauses:[{page, mark, snippet, keep, cell_end?}]}
  pdfs/<local_file>        the downloaded tender (git-ignored; re-fetch via file_url + sha256)

usage: PYTHONPATH=app/src python research/scripts/run_generalization_eval.py [--cap N] [--only T01,T02] [--label NAME]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import time
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# BID_AGENT_SRC lets a before/after comparison score an older checkout of app/src on the same annotations.
sys.path.insert(0, os.environ.get("BID_AGENT_SRC", str(ROOT / "app" / "src")))

from bid_agent.agent import BidAgentOrchestrator  # noqa: E402
from bid_agent.models import SourceStatus  # noqa: E402
from bid_agent.storage import ProjectStore  # noqa: E402

GEN = Path(os.environ.get("GEN_DIR", ROOT / "research" / "generalization"))


def squash(text: str) -> str:
    return re.sub(r"[\s　]+", "", text or "")


def bigrams(text: str) -> set[str]:
    t = re.sub(r"[^一-鿿A-Za-z0-9≥≤<>%.]", "", text or "")
    return {t[i : i + 2] for i in range(len(t) - 1)}


def snippet_hits(snippet: str, req_text: str) -> bool:
    s = squash(snippet)
    if len(s) >= 2 and s[:10] in squash(req_text):
        return True
    sb = bigrams(s)
    if len(sb) < 3:
        return False
    return len(sb & bigrams(req_text)) / len(sb) >= 0.7


def score(reqs: list, ann: dict) -> dict:
    gt = [c for c in ann["clauses"] if c.get("keep", True)]
    offset = ann.get("printed_offset")
    per = []
    for c in gt:
        anywhere = [r for r in reqs if snippet_hits(c["snippet"], r.raw_text)]
        on_page = [r for r in anywhere if c["page"] in r.pdf_pages]
        want = "is_mandatory" if c["mark"] == "star" else "is_triangle"
        flagged = [r for r in on_page if getattr(r, want)]
        # Content completeness: the clause's text must run to the end of its table cell
        # (annotations' cell_end, taken from the drawn grid by annotate_cell_ends.py).
        content_ok = None
        if c.get("cell_end"):
            # NFKC: the tool normalizes full-width punctuation ("（，）" → "(,)"), the PDF text does not.
            end = unicodedata.normalize("NFKC", squash(c["cell_end"]))
            content_ok = any(end in unicodedata.normalize("NFKC", squash(r.raw_text)) for r in flagged)
        printed_ok = None
        if on_page and offset is not None:
            printed_ok = any(p == c["page"] - offset for r in on_page for p in r.printed_pages if p is not None)
        per.append(
            {
                "page": c["page"],
                "mark": c["mark"],
                "snippet": c["snippet"],
                "found_anywhere": bool(anywhere),
                "found_on_page": bool(on_page),
                "flag_ok": bool(flagged),
                "printed_ok": printed_ok,
                "content_ok": content_ok,
                "req_ids": [r.req_id for r in on_page][:3],
            }
        )

    def rate(key, subset):
        return round(sum(1 for x in subset if x[key]) / len(subset), 3) if subset else None

    stars = [x for x in per if x["mark"] == "star"]
    tris = [x for x in per if x["mark"] == "triangle"]
    matched = [x for x in per if x["found_on_page"]]
    printed_checked = [x for x in matched if x["printed_ok"] is not None]
    content_checked = [x for x in per if x["content_ok"] is not None]
    gt_req_ids = {rid for x in per for rid in x["req_ids"]}
    # 多标 = items the tool actually flagged ★/▲ that match no ground-truth clause.
    star_flagged = [r for r in reqs if r.is_mandatory and "★" in r.raw_text]
    tri_flagged = [r for r in reqs if r.is_triangle]
    return {
        "gt_star": len(stars),
        "gt_triangle": len(tris),
        "recall_star": rate("flag_ok", stars),
        "recall_triangle": rate("flag_ok", tris),
        "recall_any_mark": rate("flag_ok", per),
        "found_text_any_page": rate("found_anywhere", per),
        "page_binding_ok": round(len(matched) / max(1, sum(x["found_anywhere"] for x in per)), 3) if per else None,
        "printed_page_ok": rate("printed_ok", printed_checked),
        "content_checked": len(content_checked),
        "content_complete": rate("content_ok", content_checked),
        "content_truncated": [x["snippet"] for x in content_checked if not x["content_ok"]],
        "extra_star_reqs": len([r for r in star_flagged if r.req_id not in gt_req_ids]),
        "extra_triangle_reqs": len([r for r in tri_flagged if r.req_id not in gt_req_ids]),
        "mandatory_by_keyword_only": len([r for r in reqs if r.is_mandatory and "★" not in r.raw_text]),
        "misses": [x for x in per if not x["flag_ok"]],
    }


def run_one(entry: dict, ann: dict, cap: int | None) -> dict:
    pdf = GEN / "pdfs" / entry["local_file"]
    data = pdf.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    with tempfile.TemporaryDirectory() as tmp:
        orch = BidAgentOrchestrator(
            store=ProjectStore(db_path=Path(tmp) / "eval.sqlite3"), upload_root=Path(tmp) / "uploads"
        )
        t0 = time.monotonic()
        state = orch.create_project_from_upload(
            tender_filename=f"{entry['id']}.pdf",
            tender_bytes=data,
            page_range=ann["tech_pages"],
            **({"max_items": cap} if cap is not None else {}),
            use_llm=False,
            use_ocr=True,
            max_ocr_pages=999,
        )
        elapsed = time.monotonic() - t0
    reqs = list(state.requirements.values())
    warnings = [w for st in state.agent_steps for w in (st.details.get("warnings") or [])]
    n_pages = len(set(f.pdf_page for f in state.fragments.values()))
    import fitz

    with fitz.open(pdf) as doc:
        scope = {f.pdf_page for f in state.fragments.values()}
        textless = sorted(p for p in scope if len(doc[p - 1].get_text("text").strip()) < 20)
    pending_ocr = sorted({f.pdf_page for f in state.fragments.values() if f.label == "scanned_page"})
    doubt = [r for r in reqs if r.source_status == SourceStatus.OCR_WARNING]
    return {
        "id": entry["id"],
        "sha256_ok": sha == entry.get("sha256", sha),
        "pages_in_scope": n_pages,
        "seconds": round(elapsed, 1),
        "seconds_per_page": round(elapsed / max(1, n_pages), 2),
        "requirements": len(reqs),
        "cap_hit": any("上限" in w for w in warnings),
        "ocr_doubt_reqs": len(doubt),
        "ocr_doubt_rate": round(len(doubt) / len(reqs), 3) if reqs else None,
        "doc_summary": state.docs[0].summary if state.docs else "",
        "scanned_pages": len(textless),
        "scanned_pages_left_unread": len(pending_ocr),
        **score(reqs, ann),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cap", type=int, default=None, help="override max_items (default: the product's own default)")
    ap.add_argument("--only", default="")
    ap.add_argument("--label", default="")
    args = ap.parse_args()

    manifest = json.loads((GEN / "manifest.json").read_text(encoding="utf-8"))
    only = {x.strip() for x in args.only.split(",") if x.strip()}
    results = []
    for entry in manifest:
        if only and entry["id"] not in only:
            continue
        ann_path = GEN / "annotations" / f"{entry['id']}.json"
        if not ann_path.exists():
            print(f"[skip] {entry['id']}: no annotation")
            continue
        ann = json.loads(ann_path.read_text(encoding="utf-8"))
        try:
            res = run_one(entry, ann, args.cap)
        except Exception as exc:  # report, keep going
            res = {"id": entry["id"], "error": f"{type(exc).__name__}: {exc}"}
        res.update({k: entry.get(k) for k in ("title", "region", "category", "scanned")})
        results.append(res)
        print(
            f"{res['id']}: reqs={res.get('requirements')} ★{res.get('gt_star')} recall={res.get('recall_star')} "
            f"▲{res.get('gt_triangle')} recall={res.get('recall_triangle')} t={res.get('seconds')}s "
            f"doubt={res.get('ocr_doubt_reqs')} cap_hit={res.get('cap_hit')} {res.get('error', '')}"
        )

    label = args.label or (f"cap{args.cap}" if args.cap is not None else "default")
    out = GEN / "results" / f"{label}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
