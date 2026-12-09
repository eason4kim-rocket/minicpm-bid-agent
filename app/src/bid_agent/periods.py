"""Warranty periods written as "36个月", "5 年" or "五年", in tender clauses and company facts."""

from __future__ import annotations

import re
from typing import Optional

_CN = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_NUM = r"(?<![\d.近])(\d{1,3}|[一二两三四五六七八九十]{1,3})"
_UNIT = r"\s*(个月|年)(?![\d度份代])"
_WARRANTY = r"(?:免费维护|质保|保修|维保)"
# Up to 20 characters between the word and the number, within one sentence, but not
# "每增加1年" (a scoring step) or "质保期满后3年" (a period after the warranty).
_GAP = r"(?:(?!每|增加|满后|以后|之后|延长)[^\d。；;!?！？]){0,20}?"
_IN_CONTEXT = re.compile(_WARRANTY + _GAP + _NUM + _UNIT)
_ANYWHERE = re.compile(_NUM + _UNIT)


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


def _period(m: re.Match) -> Optional[tuple[int, str]]:
    value = _to_int(m.group(1))
    if not value:
        return None
    return value, "months" if m.group(2) == "个月" else "years"


def warranty_period(text: str) -> Optional[tuple[int, str]]:
    """The first warranty period a tender clause asks for, e.g. (5, "years")."""
    for m in _IN_CONTEXT.finditer(text):
        found = _period(m)
        if found:
            return found
    return None


def warranty_spec(text: str) -> Optional[dict]:
    """A >= check for the clause's warranty period, or None when it names none."""
    found = warranty_period(text)
    if not found:
        return None
    value, unit = found
    shown = f"{value}个月" if unit == "months" else f"{value}年"
    return {
        "metric": f"warranty_{unit}",
        "op": ">=",
        "value": value,
        "unit": unit,
        "label": f"免费维护/质保≥{shown}",
    }


def fact_period(text: str) -> Optional[tuple[float, str]]:
    """The period a company fact states: a warranty period first, else the first months,
    else the first years figure. "2023年" is a date, not a period."""
    found = warranty_period(text)
    if not found:
        for unit in ("个月", "年"):
            for m in _ANYWHERE.finditer(text):
                if m.group(2) == unit:
                    found = _period(m)
                    if found:
                        break
            if found:
                break
    if not found:
        return None
    return float(found[0]), found[1]
