"""Warranty periods written as "36个月", "5 年" or "五年", in tender clauses and company facts."""

from __future__ import annotations

import re
from typing import Optional

_CN = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_NUM = r"(?<![\d.近])(\d{1,3}|[一二两三四五六七八九十]{1,3})"
_UNIT = r"\s*(个月|年)(?![\d度份代])"
# Not 质保金/保修金 (a deposit refunded after a period) and not the 维保 inside 运维保障.
_WARRANTY = r"(?:免费维护|质保(?!金)|保修(?!金)|(?<!运)维保)"
# Up to 20 characters between the word and the number, within one clause of one sentence, but
# not "每增加1年" (a scoring step), "质保期满后3年" (a period after the warranty) or
# "质保期内提供5年升级" (an obligation during the warranty).
_GAP = r"(?:(?!每|增加|满后|以后|之后|延长|期内)[^\d。；;!?！？，,]){0,20}?"
# "提供3年质保", "24个月免费维护", "6年免费质保服务": the period before the word.
_AFTER = r"(?:的)?(?:整机|免费|基础|原厂)*(?:质保(?!金)|保修(?!金)|维保|维护)"
_BEFORE_RE = re.compile(_WARRANTY + _GAP + _NUM + _UNIT)
_AFTER_RE = re.compile(_NUM + _UNIT + _AFTER)
# "质保期满后提供3年维护", "每增加1年质保", "延长2年质保": not the warranty period asked for.
_NOT_THE_WARRANTY = re.compile(r"每|增加|满后|以后|之后|延长")
_CLAUSE_HEAD = re.compile(r"[。；;!?！？，,]")
_MONTHS_ANYWHERE = re.compile(r"(?<![\d.])(\d{1,3})\s*个月")

UNIT_ZH = {"months": "个月", "years": "年", "items": "项"}


def _to_int(s: str) -> Optional[int]:
    if s.isdigit():
        return int(s)
    if "十" not in s:
        return _CN.get(s) if len(s) == 1 else None
    tens, _, ones = s.partition("十")
    if len(tens) > 1 or len(ones) > 1:
        return None
    t = _CN.get(tens, 0) if tens else 1
    o = _CN.get(ones, 0) if ones else 0
    if (tens and not t) or (ones and not o):
        return None
    return t * 10 + o


def to_months(value: float, unit: str) -> float:
    return float(value) * 12.0 if unit == "years" else float(value)


def warranty_periods(text: str) -> list[tuple[int, str]]:
    """Every warranty period the text states, in reading order, e.g. [(1, "years"), (5, "years")]."""
    found: list[tuple[int, int, str]] = []
    for rx in (_BEFORE_RE, _AFTER_RE):
        for m in rx.finditer(text):
            if rx is _AFTER_RE and _NOT_THE_WARRANTY.search(_CLAUSE_HEAD.split(text[: m.start()])[-1]):
                continue
            value = _to_int(m.group(1))
            if value:
                found.append((m.start(1), value, "months" if m.group(2) == "个月" else "years"))
    seen: set[int] = set()
    periods = []
    for pos, value, unit in sorted(found):
        if pos not in seen:
            seen.add(pos)
            periods.append((value, unit))
    return periods


def _shown(value: float, unit: str) -> str:
    return f"{value:g}{UNIT_ZH.get(unit, unit)}"


def warranty_spec(text: str) -> Optional[dict]:
    """A >= check for the clause's warranty period, or None when it names none.

    A clause naming several periods ("整机不少于1年，核心部件不少于5年") keeps all of them:
    value is the longest, min_value the shortest, and rules compare each side's range."""
    periods = warranty_periods(text)
    if not periods:
        return None
    unit = "years" if all(u == "years" for _, u in periods) else "months"
    in_unit = [to_months(v, u) / (12.0 if unit == "years" else 1.0) for v, u in periods]
    hi, lo = max(in_unit), min(in_unit)
    shown = "、".join(dict.fromkeys(_shown(v, u) for v, u in periods))
    spec = {
        "metric": f"warranty_{unit}",
        "op": ">=",
        "value": hi if hi != int(hi) else int(hi),
        "unit": unit,
        "label": f"免费维护/质保≥{shown}",
    }
    if lo != hi:
        spec["min_value"] = lo if lo != int(lo) else int(lo)
        spec["label"] += "（条款含多个质保期）"
    return spec


def fact_period(text: str) -> Optional[tuple[float, str]]:
    """The period a company fact states: its first warranty period, else the first "N个月".

    A bare "N年" outside a warranty context is not taken: "成立十年" or "2023年" is no warranty."""
    periods = warranty_periods(text)
    if periods:
        return float(periods[0][0]), periods[0][1]
    m = _MONTHS_ANYWHERE.search(text)
    if m and int(m.group(1)):
        return float(m.group(1)), "months"
    return None
