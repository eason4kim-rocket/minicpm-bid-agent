"""Score how many real invalid-bid (废标) reasons the tool would stop, from
research/invalid_bid_reasons/{reasons.jsonl, coverage.tsv}.

coverage.tsv levels: A 自动拦截 (a rule/gate blocks the confirmed export without human judgement),
R 强制复核 (the clause is extracted/flagged and must be confirmed before the confirmed export, but
whether the response is right is a human call; split by whether the clause carries ★/▲), N 不能 (outside the tool's inputs, or in scope with no rule today).
in_scope: Y (a defect in responding to tender clauses), N (fraud, collusion, qualification, price,
seal/signature, SME forms…), ? (reason too vague to tell).

usage: python research/scripts/score_invalid_bid_coverage.py
"""
from __future__ import annotations

import collections
import csv
import json
from pathlib import Path

D = Path(__file__).resolve().parents[2] / "research" / "invalid_bid_reasons"


def main() -> None:
    reasons = {r["id"]: r for r in map(json.loads, (D / "reasons.jsonl").read_text(encoding="utf-8").splitlines())}
    with (D / "coverage.tsv").open(encoding="utf-8") as fh:
        cov = {row["id"]: row for row in csv.DictReader(fh, delimiter="\t")}
    assert set(reasons) == set(cov), set(reasons) ^ set(cov)

    groups = {
        "upheld（采购结果/投诉维持）": [i for i, r in reasons.items() if r["verdict_status"] == "upheld"],
        "penalty_case（行政处罚）": [i for i, r in reasons.items() if r["verdict_status"] == "penalty_case"],
        "overturned/disputed": [i for i, r in reasons.items() if r["verdict_status"] in {"overturned", "disputed"}],
        "全部": list(reasons),
    }
    out = {}
    for name, ids in groups.items():
        scope = collections.Counter(cov[i]["in_scope"] for i in ids)
        inscope = [i for i in ids if cov[i]["in_scope"] == "Y"]
        lv = collections.Counter(cov[i]["level"] for i in inscope)
        # R on a ★/▲ clause is confirmed row by row only (batch confirm skips marked rows); R on an
        # unmarked clause still needs confirmation but can go through 一键确认 once it has evidence.
        r_marked = sum(1 for i in inscope if cov[i]["level"] == "R" and reasons[i]["clause_mark"] in {"★", "▲"})
        n = len(inscope)
        out[name] = {
            "total": len(ids),
            "in_scope": n,
            "out_of_scope": scope["N"],
            "unclear": scope["?"],
            "auto_block": lv["A"],
            "forced_review": lv["R"],
            "forced_review_marked": r_marked,
            "forced_review_unmarked": lv["R"] - r_marked,
            "no_rule": lv["N"],
            "auto_block_rate": round(lv["A"] / n, 3) if n else None,
            "auto_or_review_rate": round((lv["A"] + lv["R"]) / n, 3) if n else None,
            "auto_or_row_by_row_rate": round((lv["A"] + r_marked) / n, 3) if n else None,
        }
        print(name, out[name])
    by_cat = collections.defaultdict(collections.Counter)
    for i in groups["upheld（采购结果/投诉维持）"]:
        by_cat[reasons[i]["category"]][cov[i]["in_scope"] + cov[i]["level"]] += 1
    out["upheld_by_category"] = {k: dict(v) for k, v in sorted(by_cat.items())}
    (D / "coverage_summary.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    for k, v in out["upheld_by_category"].items():
        print(f"  {k}: {v}")


if __name__ == "__main__":
    main()
