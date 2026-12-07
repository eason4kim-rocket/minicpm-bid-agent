"""End-to-end check of the workbench drafting chain with the live local MiniCPM model.

Unlike the 44-task probe (single questions on given pages), this drives the real application path:
BidAgentOrchestrator.create_project(use_llm=True) -> per-row grounded drafting -> rule checks.
For every row the model drafted it records whether the draft stays inside the company facts.

Usage (from repo root, llama-server with MiniCPM5-15B-A2.5B on 127.0.0.1:18849):
    PYTHONPATH=app/src python3 research/scripts/run_app_chain_eval.py --run-name app-chain-minicpm5-15b-a2.5b-q4
"""

from __future__ import annotations

import argparse
import json
import platform
import re
import statistics
import tempfile
import time
from pathlib import Path

from bid_agent.agent import BidAgentOrchestrator
from bid_agent.model_gateway import LocalMiniCPMGateway
from bid_agent.rules import match_facts_for_requirement
from bid_agent.storage import ProjectStore

ROOT = Path(__file__).resolve().parents[1]
SCOPES = ["hn_core_demo", "hn_full_85", "sx_regression"]
NUM_RE = re.compile(r"\d+(?:\.\d+)?")
MAX_DRAFT_CHARS = 140  # stated limit in the drafting prompt


def _numbers(text: str) -> set[str]:
    return {n.rstrip("0").rstrip(".") if "." in n else n for n in NUM_RE.findall(text or "")}


def check_row(state, row) -> dict | None:
    if not row.last_updated_by_model or not row.last_updated_by_model.startswith("minicpm_local"):
        return None
    req = state.requirements[row.req_id]
    facts = match_facts_for_requirement(req, state.facts)
    draft = row.model_draft or ""
    allowed_src = " ".join(
        [req.raw_text, req.req_id, state.product_model or ""]
        + [
            " ".join(
                str(x or "")
                for x in (
                    f.raw_excerpt,
                    f.actual_response_spec,
                    f.summary,
                    f.product_model,
                    f.evidence_page_hint,
                    f.doc_name,
                    f.metric_value,
                    f.scope,
                    json.dumps(f.extra_metrics, ensure_ascii=False),
                )
            )
            for f in facts
        ]
    )
    unsupported = sorted(_numbers(draft) - _numbers(allowed_src))
    codes = sorted({i.code for i in row.issues})
    declined = "LLM_DECLINED_INSUFFICIENT_FACTS" in codes
    if declined:
        unsupported = []  # the declined text is not used as the response; draft is the deterministic fact text
    return {
        "req_id": row.req_id,
        "status": row.status.value if hasattr(row.status, "value") else str(row.status),
        "llm_declined": declined,
        "draft": draft,
        "chars": len(draft),
        "over_length": len(draft) > MAX_DRAFT_CHARS,
        "copy_paste_similarity": round(row.copy_paste_similarity or 0.0, 3),
        "model_drift_flagged": "DRAFT_MODEL_DRIFT" in codes,
        "unsupported_numbers": unsupported,
        "fact_models": sorted({f.product_model for f in facts if f.product_model}),
        "issue_codes": codes,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-name", default="app-chain-minicpm5-15b-a2.5b-q4")
    ap.add_argument("--scopes", default=",".join(SCOPES))
    args = ap.parse_args()

    gateway = LocalMiniCPMGateway()
    health = gateway.health_status()
    if not health["llm"]["online"]:
        raise SystemExit(f"Local LLM offline: {health['llm']}")

    out = ROOT / "runs" / args.run_name
    out.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="app-chain-"))
    orch = BidAgentOrchestrator(store=ProjectStore(db_path=tmp / "eval.sqlite3"), gateway=gateway)

    report: dict = {
        "run_name": args.run_name,
        "platform": platform.platform(),
        "llm_base_url": gateway.config.llm_base_url,
        "llm_model_name": gateway.config.llm_model_name,
        "temperature": 0,
        "unsupported_number_rule": "digits in the draft that appear in neither the requirement text nor any matched company fact",
        "scopes": {},
    }
    all_rows: list[dict] = []
    for scope in args.scopes.split(","):
        t0 = time.perf_counter()
        state = orch.create_project(scope_mode=scope, use_llm=True)
        secs = time.perf_counter() - t0
        checked = [c for c in (check_row(state, r) for r in state.rows) if c]
        # Length / copy-paste stats describe the model's own drafts; declined rows hold fact text, not model text.
        drafted = [c for c in checked if not c["llm_declined"]]
        with_facts = sum(1 for r in state.rows if match_facts_for_requirement(state.requirements[r.req_id], state.facts))
        for c in checked:
            c["scope"] = scope
        all_rows.extend(checked)
        report["scopes"][scope] = {
            "rows": len(state.rows),
            "rows_with_company_facts": with_facts,
            "rows_drafted_by_llm": len(checked),
            "seconds_total": round(secs, 1),
            "llm_declined_insufficient_facts": sum(c["llm_declined"] for c in checked),
            "model_drift_flagged": sum(c["model_drift_flagged"] for c in checked),
            "drafts_with_unsupported_numbers": sum(bool(c["unsupported_numbers"]) for c in checked),
            "model_drafts_used": len(drafted),
            "over_length": sum(c["over_length"] for c in drafted),
            "copy_paste_ge_085": sum(c["copy_paste_similarity"] >= 0.85 for c in drafted),
            "max_copy_paste_similarity": max((c["copy_paste_similarity"] for c in drafted), default=0.0),
            "median_chars": statistics.median([c["chars"] for c in drafted]) if drafted else 0,
        }
        print(json.dumps({scope: report["scopes"][scope]}, ensure_ascii=False), flush=True)

    with (out / "rows.jsonl").open("w", encoding="utf-8") as f:
        for c in all_rows:
            f.write(json.dumps(c, ensure_ascii=False) + "\n")
    (out / "summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
