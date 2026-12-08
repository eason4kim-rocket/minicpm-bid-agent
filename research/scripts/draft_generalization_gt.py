"""Draft ★/▲ ground-truth candidates for a new tender from its PDF text layer.

The draft is NOT ground truth by itself: an annotator must review it against rendered
page images (render_pages option), drop explanatory lines ("标注★的为实质性条款"),
and add marks the text layer missed (symbol fonts, scanned pages).

usage: python draft_generalization_gt.py PDF PAGES OUT_JSON [--render DIR]
  PAGES like "41-63" (1-based PDF pages, the technical-requirements section)
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import fitz

MARKS = {"★": "star", "▲": "triangle"}
EXPLAIN_RE = re.compile(r"(标注|标有|带有|注有|打)?[“\"]?[★▲][”\"]?(号|的|为|条款|项|参数|标识)")


def parse_pages(spec: str, total: int) -> list[int]:
    pages: list[int] = []
    for part in spec.split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-", 1)
            pages.extend(range(int(a), min(int(b), total) + 1))
        elif part:
            pages.append(int(part))
    return [p for p in pages if 1 <= p <= total]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf")
    ap.add_argument("pages")
    ap.add_argument("out")
    ap.add_argument("--render", default="")
    ap.add_argument("--dpi", type=int, default=110)
    args = ap.parse_args()

    clauses = []
    with fitz.open(args.pdf) as pdf:
        pages = parse_pages(args.pages, len(pdf))
        textless = []
        for p in pages:
            page = pdf[p - 1]
            text = page.get_text("text")
            if len(text.strip()) < 20:
                textless.append(p)
            for line in text.splitlines():
                s = line.strip()
                for mark, kind in MARKS.items():
                    if mark not in s:
                        continue
                    after = s.split(mark, 1)[1].strip()
                    clauses.append(
                        {
                            "page": p,
                            "mark": kind,
                            "snippet": re.sub(r"\s+", "", after)[:14],
                            "line": s[:160],
                            "likely_explanation": bool(EXPLAIN_RE.search(s)) and len(after) < 4 or "为实质性" in s,
                            "keep": True,
                        }
                    )
            if args.render:
                out_dir = Path(args.render)
                out_dir.mkdir(parents=True, exist_ok=True)
                page.get_pixmap(dpi=args.dpi).save(out_dir / f"p{p:03d}.png")

    Path(args.out).write_text(
        json.dumps(
            {
                "pdf": str(args.pdf),
                "tech_pages": args.pages,
                "textless_pages": textless,
                "method": "text_layer_draft (needs visual review)",
                "clauses": clauses,
            },
            ensure_ascii=False,
            indent=1,
        ),
        encoding="utf-8",
    )
    stars = sum(c["mark"] == "star" for c in clauses)
    tris = sum(c["mark"] == "triangle" for c in clauses)
    print(f"{len(pages)} pages, textless={len(textless)}, ★={stars}, ▲={tris}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
