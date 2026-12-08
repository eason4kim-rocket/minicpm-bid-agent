"""Add `cell_end` to ★/▲ annotations whose mark sits inside a ruled table cell.

`cell_end` is the last characters of the cell text from the mark onwards, read straight from the
PDF's drawn grid (page.get_textbox on the cell rectangle), independent of the extraction code. The
eval uses it to check that an extracted clause carries its whole cell, not just the first line.
Clauses outside a ruled cell, or sharing their cell with other marks or numbered
sub-items, get cell_end = null and are not scored for completeness.

usage: python annotate_cell_ends.py ID [ID ...]   (reads/writes research/generalization/annotations)
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import fitz

GEN = Path(__file__).resolve().parents[1] / "generalization"
END_CHARS = 8
SUBITEM_RE = re.compile(r"[（(]?\d{1,2}[)）、.．](?![\d.])")


def grid(page: "fitz.Page"):
    hs, vs = [], []
    for d in page.get_drawings():
        for it in d.get("items", []):
            if it[0] == "l":
                a, b = it[1], it[2]
                if abs(a.y - b.y) < 1.5 and abs(a.x - b.x) > 10:
                    hs.append((min(a.x, b.x), max(a.x, b.x), (a.y + b.y) / 2))
                elif abs(a.x - b.x) < 1.5 and abs(a.y - b.y) > 5:
                    vs.append((min(a.y, b.y), max(a.y, b.y), (a.x + b.x) / 2))
            elif it[0] == "re":
                r = it[1]
                if r.height < 2 and r.width > 10:
                    hs.append((r.x0, r.x1, (r.y0 + r.y1) / 2))
                elif r.width < 2 and r.height > 5:
                    vs.append((r.y0, r.y1, (r.x0 + r.x1) / 2))
                elif r.width > 10 and r.height > 5:
                    hs += [(r.x0, r.x1, r.y0), (r.x0, r.x1, r.y1)]
                    vs += [(r.y0, r.y1, r.x0), (r.y0, r.y1, r.x1)]
    return hs, vs


def cell_of(pt: "fitz.Point", hs, vs) -> "fitz.Rect | None":
    up = [y for x0, x1, y in hs if x0 - 1 <= pt.x <= x1 + 1 and y <= pt.y]
    dn = [y for x0, x1, y in hs if x0 - 1 <= pt.x <= x1 + 1 and y > pt.y]
    lf = [x for y0, y1, x in vs if y0 - 1 <= pt.y <= y1 + 1 and x <= pt.x]
    rt = [x for y0, y1, x in vs if y0 - 1 <= pt.y <= y1 + 1 and x > pt.x]
    if not (up and dn and lf and rt):
        return None
    return fitz.Rect(max(lf), max(up), min(rt), min(dn))


def squash(t: str) -> str:
    return re.sub(r"\s+", "", t or "")


def main() -> int:
    for cid in sys.argv[1:]:
        path = GEN / "annotations" / f"{cid}.json"
        ann = json.loads(path.read_text(encoding="utf-8"))
        doc = fitz.open(GEN / ann["pdf"]) if (GEN / ann["pdf"]).exists() else None
        if doc is None:
            man = {e["id"]: e for e in json.loads((GEN / "manifest.json").read_text(encoding="utf-8"))}
            doc = fitz.open(GEN / "pdfs" / man[cid]["local_file"])
        cache: dict[int, tuple] = {}
        n = 0
        for c in ann["clauses"]:
            c["cell_end"] = None
            if not c.get("keep", True):
                continue
            page = doc[c["page"] - 1]
            if c["page"] not in cache:
                cache[c["page"]] = grid(page)
            hs, vs = cache[c["page"]]
            sym = "★" if c["mark"] == "star" else "▲"
            # Locate this clause's mark: the mark glyph whose following text starts the annotated line.
            want = squash(c.get("line", ""))
            for q in page.search_for(sym):
                cell = cell_of(fitz.Point((q.x0 + q.x1) / 2, (q.y0 + q.y1) / 2), hs, vs)
                if cell is None or cell.height > page.rect.height * 0.6:
                    continue
                raw = page.get_textbox(cell)
                text = squash(raw)
                k = text.find(want[:8]) if want else -1
                if k < 0:
                    continue
                tail = text[k:]
                # Scored only when the cell holds this one clause: no other mark, and no line after
                # the clause's first line opening a numbered sub-item ("（2）", "3.") that could be a
                # separate clause.
                lines = [squash(ln) for ln in raw.splitlines() if squash(ln)]
                first = next((i for i, ln in enumerate(lines) if want[:4] in ln), 0)
                numbered_after = any(SUBITEM_RE.match(ln) for ln in lines[first + 1 :])
                one_clause = len(re.findall(r"[★▲]", text)) == 1 and not numbered_after
                # The page's last row may run on to the next page: score it only if it visibly ends.
                last_row = cell.y1 >= max(y for _, _, y in hs) - 1.5
                ends = not last_row or tail[-1:] in "。；;）)"
                if one_clause and ends and len(tail) > END_CHARS + 2:
                    c["cell_end"] = tail[-END_CHARS:]
                    n += 1
                break
        path.write_text(json.dumps(ann, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"{cid}: cell_end for {n}/{sum(1 for c in ann['clauses'] if c.get('keep', True))} clauses")
    return 0


if __name__ == "__main__":
    sys.exit(main())
