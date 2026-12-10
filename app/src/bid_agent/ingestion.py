"""Arbitrary user-uploaded tender PDF & company DOCX/PDF/TXT ingestion pipeline."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, NamedTuple, Optional
from uuid import uuid4

import fitz  # PyMuPDF

from .company_docs import read_company_document, retrieve_passages
from .judge import wants_judgement
from .model_gateway import LocalMiniCPMGateway
from .periods import fact_period, warranty_spec
from .proofs import first_model, model_tokens, required_proofs
from .models import (
    CompanyFact,
    DocumentFragment,
    DocumentRecord,
    RequirementItem,
    SourceStatus,
)
from .ocr_index import normalize_ocr_text

DEFAULT_UPLOAD_ROOT = Path(__file__).resolve().parents[2] / ".runtime" / "uploads"

_NUMBERED_CLAUSE_RE = re.compile(
    r"^[▲★]?\s*(?:[（(]?\d{1,3}[)）\.、]|[一二三四五六七八九十]+[、\.])\s*[▲★\*]?"
)
_MARK_RE = re.compile(r"[★▲]")
# A figure wrapped onto the next line reads like item "2." / "7.": "主频≥" + "2.6GHz", "厚度不小于" + "1.5mm",
# "提供NVMe" + "7.68TB 硬盘". It continues the line when that line stops before the number it introduces.
_WRAPPED_DECIMAL_RE = re.compile(r"^\d{1,3}\.\d")
_ENDS_BEFORE_FIGURE_RE = re.compile(r"(?:[≥≤<>＞＜]|不小于|不低于|不少于|不大于|不高于|不超过|厚度|采用|为|约)$")
# After a Latin word ("NVMe"), only a figure glued to its unit ("7.68TB") continues; "1.2 泡沫罐…" after
# "≥9000KG" is the next item.
_WRAPPED_UNIT_FIGURE_RE = re.compile(r"^\d{1,3}\.\d+[A-Za-z]")


def _wrapped_figure(prev: str, line: str) -> bool:
    if not _WRAPPED_DECIMAL_RE.match(line):
        return False
    return bool(_ENDS_BEFORE_FIGURE_RE.search(prev)) or (prev[-1:].isascii() and prev[-1:].isalpha() and bool(_WRAPPED_UNIT_FIGURE_RE.match(line)))


_SECTION_HEADING_RE = re.compile(r"^[一二三四五六七八九十]+[、.][^，,。；;:：\d]{2,38}$")
# A comparison against a figure: "≥3400 流明", "不少于3年", "不高于35dB".
_SPEC_COMPARE_RE = re.compile(r"[≥≤<>＞＜]|(?:不低于|不少于|不小于|不高于|不大于|不超过|至少)\s*\d")
# "标注★的条款为实质性要求" / "以上▲内容需提供检测报告": the mark is being explained, not applied.
_MARK_EXPLANATION_RE = re.compile(
    r"(标注|标有|带有|注有|凡|打|加|以)[“\"‘]?[★▲]|[★▲][”\"’]?(号|标识|标记|标注|标明)"
    r"|[★▲][”\"’]?的(条款|参数|项|内容|指标|为|是)|以上[^。；]{0,8}[★▲]"
    # 节能/环保产品政府采购品目清单: "★A02010105 台式计算机" marks a mandatory-purchase catalogue code.
    r"|[★▲]\s*A\d{6,}|[★▲][^。；]{0,16}能效"
)
_SENTENCE_RE = re.compile(r"[^。；;!?！？]+")
_Q = r"[“\"‘”’]?"
# "凡标注“▲”的条款……" / "“▲”条款为……" / "▲号条款……": the ▲ mark itself is being explained. A bare
# "▲项目负责人须……，否则投标无效" is one clause carrying its own mark, not a rule for every ▲.
_TRI_EXPLAINED_RE = re.compile(
    r"(?:标注|标有|带有|注有|带|凡|打|加|以)" + _Q + r"▲|[“\"‘]▲[”\"’]|▲(?:号|符号|标识|标记|标注|的)"
)
_TRI_NOT_RE = re.compile(r"(?:未|没有|不|非|无)(?:标注|标有|带有|注有|带|加|打)" + _Q + r"▲")
_SUBSTANTIVE_RE = re.compile(r"实质性|无效|否决|废标")
_SCORING_RE = re.compile(r"扣|得分|加分|分值|评分")
_NEGATIVE_RE = re.compile(r"负偏离|不满足|不响应|未响应|偏离")
# "“实质性要求”是指……或者采购需求中带“▲”的条款" / "评定有实质上“▲”条款的负偏离的"
_TRI_DEFINITION_RE = re.compile(r"实质性要求" + _Q + r"(?:是指|指)([^。；]{0,60})▲|(.?)实质[性上]?" + _Q + r"▲")
_DEFINITION_EXCLUDES_RE = re.compile(r"不包括|不含|除|不属于|以外")


class TriangleRule(NamedTuple):
    """Where a tender says how ▲ clauses are treated. substantive: a 负偏离 voids the bid."""

    page: int
    sentence: str
    # A second sentence elsewhere scoring ▲ 负偏离 in points: the tender contradicts itself.
    scoring_page: Optional[int] = None
    scoring_sentence: str = ""
    chosen_pages: bool = True

    @property
    def substantive(self) -> bool:
        return self.scoring_page is None


def _triangle_sentences(text: str) -> tuple[list[str], list[str]]:
    """(sentences making ▲ substantive, sentences scoring a ▲ 负偏离 in points)."""
    declared: list[str] = []
    scored: list[str] = []
    for m in _SENTENCE_RE.finditer(text or ""):
        s = m.group()
        if "▲" not in s:
            continue
        hit = False
        for d in _TRI_DEFINITION_RE.finditer(s):
            if d.group(1) is not None:
                hit = hit or not _DEFINITION_EXCLUDES_RE.search(d.group(1))
            else:
                hit = hit or d.group(2) != "非"
        score = False
        for t in re.finditer("▲", s):
            near = s[max(0, t.start() - 4) : t.end() + 4]
            if not _TRI_EXPLAINED_RE.search(near) or _TRI_NOT_RE.search(s[max(0, t.start() - 5) : t.end() + 1]):
                continue
            # Up to the next mark or ①② item: "★为实质性要求；③标注▲的需提供检测报告" is about ★.
            tail = re.split(r"[★①②③④⑤⑥⑦⑧⑨⑩]", s[t.end() : t.end() + 50])[0]
            if _SCORING_RE.search(tail):
                score = score or bool(_NEGATIVE_RE.search(tail))
            elif _SUBSTANTIVE_RE.search(tail):
                hit = True
        if hit:
            declared.append(s)
        if score:
            scored.append(s)
    return declared, scored


def _squash_page(blocks: list[str]) -> str:
    # Joined without breaks: PDFs wrap one sentence over several blocks ("…负偏离的条款，" / "或者…带“▲”的条款").
    return "".join(re.sub(r"\s+", "", b) for b in blocks)


def triangle_rule_sentence(text: str) -> Optional[str]:
    """The sentence declaring ▲ clauses substantive in one block of text, or None."""
    declared, _ = _triangle_sentences(re.sub(r"\s+", "", text or ""))
    return next((s for s in declared if re.search(r"无效|否决|废标", s)), declared[0] if declared else None)


def find_triangle_rule(
    fragments: dict[str, DocumentFragment], pdf_path: Optional[Path] = None
) -> Optional[TriangleRule]:
    """How the tender treats ▲, from the chosen fragments and (when given) every text-layer page.

    The rule often sits in 投标须知, outside the pages chosen for clause extraction.
    """
    pages: dict[int, str] = {}
    chosen = {f.pdf_page for f in fragments.values()}
    if pdf_path is not None:
        with fitz.open(pdf_path) as pdf:
            for i, page in enumerate(pdf):
                pages[i + 1] = _squash_page([page.get_text()])
    for page_no in sorted(chosen):  # OCR'd scanned pages only exist as fragments
        pages[page_no] = _squash_page([f.normalized_text for f in fragments.values() if f.pdf_page == page_no])
    declared: Optional[tuple[int, str]] = None
    scored: Optional[tuple[int, str]] = None
    for page_no in sorted(pages):
        d, sc = _triangle_sentences(pages[page_no])
        if d and declared is None:
            declared = (page_no, next((s for s in d if re.search(r"无效|否决|废标", s)), d[0]))
        if sc and scored is None:
            scored = (page_no, sc[0])
    if declared is None:
        return None
    return TriangleRule(
        page=declared[0],
        sentence=declared[1],
        scoring_page=scored[0] if scored else None,
        scoring_sentence=scored[1] if scored else "",
        chosen_pages=declared[0] in chosen,
    )


_UNSET: object = object()


_CATALOG_LINE_RE = re.compile(r"A0\d{5,}|能效限定值|品目清单")
# A marked heading this short is a label ("▲质保期", "1.★服务期限") whose content sits in the next cell/line.
_SHORT_HEADING_MAX = 16
_CONTINUATION_MAX = 160
_PRINTED_PAGE_RE = re.compile(r"(?:第\s*(\d{1,4})\s*页|^\s*[-—–]?\s*(\d{1,4})\s*[-—–]?\s*$)")
_REQUIREMENT_HINT_KEYWORDS = (
    "支持",
    "具备",
    "提供",
    "满足",
    "要求",
    "必须",
    "不得",
    "应当",
    "应能",
    "不少于",
    "不低于",
    "不高于",
    "免费维护",
    "质保",
    "响应",
    "业绩",
    "著作权",
    "▲",
    "★",
)


def parse_page_range(page_range_str: str, total_pages: int) -> list[int]:
    """Parse expressions like '33-41,51' into sorted 1-based page numbers."""
    raw = (page_range_str or "").strip()
    if not raw:
        return list(range(1, total_pages + 1))
    pages: set[int] = set()
    for part in re.split(r"[,，\s]+", raw):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a_str, b_str = part.split("-", 1)
            if a_str.isdigit() and b_str.isdigit():
                a, b = int(a_str), int(b_str)
                lo, hi = min(a, b), max(a, b)
                for p in range(max(1, lo), min(total_pages, hi) + 1):
                    pages.add(p)
        elif part.isdigit():
            p = int(part)
            if 1 <= p <= total_pages:
                pages.add(p)
    return sorted(pages) or list(range(1, min(total_pages, 30) + 1))


def save_uploaded_bytes(
    project_id: str,
    filename: str,
    content: bytes,
    upload_root: Optional[Path] = None,
) -> tuple[Path, str]:
    root = (upload_root or DEFAULT_UPLOAD_ROOT) / project_id
    root.mkdir(parents=True, exist_ok=True)
    safe_name = Path(filename).name.replace("/", "_").replace("\\", "_")
    dest = root / safe_name
    dest.write_bytes(content)
    sha = hashlib.sha256(content).hexdigest()
    return dest, sha


def _horizontal_rules(page: "fitz.Page") -> list[tuple[float, float, float]]:
    """Horizontal ruling segments (x0, x1, y) drawn on a page: table row borders."""
    rules: list[tuple[float, float, float]] = []
    try:
        drawings = page.get_drawings()
    except Exception:  # damaged vector content: fall back to text geometry only
        return rules
    for d in drawings:
        for item in d.get("items", []):
            if item[0] == "l":
                p1, p2 = item[1], item[2]
                if abs(p1.y - p2.y) < 1.5 and abs(p1.x - p2.x) > 20:
                    rules.append((min(p1.x, p2.x), max(p1.x, p2.x), (p1.y + p2.y) / 2))
            elif item[0] == "re":
                r = item[1]
                if r.width > 20 and r.height < 2:
                    rules.append((r.x0, r.x1, (r.y0 + r.y1) / 2))
                elif r.width > 20:  # a cell drawn as a rectangle: its top and bottom edges
                    rules.extend([(r.x0, r.x1, r.y0), (r.x0, r.x1, r.y1)])
    return rules


def _row_band(bbox: list[float], rules: list[tuple[float, float, float]], page_h: float) -> list[float]:
    """The ruled table row around a text box: nearest rules above and below that span its centre."""
    cx = (bbox[0] + bbox[2]) / 2
    cy = (bbox[1] + bbox[3]) / 2
    spanning = [y for x0, x1, y in rules if x0 - 1 <= cx <= x1 + 1]
    above = [y for y in spanning if y <= bbox[1] + 2]
    below = [y for y in spanning if y >= bbox[3] - 2]
    if not above or not below:
        return []
    top, bottom = max(above), min(below)
    if bottom - top > page_h * 0.5 or top >= cy or bottom <= cy:
        return []
    return [round(top, 1), round(bottom, 1)]


def parse_uploaded_tender_pdf(
    pdf_path: Path,
    doc_id: str,
    source_id: str,
    *,
    page_range: str = "",
) -> tuple[DocumentRecord, dict[str, DocumentFragment], list[int]]:
    """Parse any user-uploaded tender PDF into bbox-accurate DocumentFragments.

    Uses PyMuPDF text blocks on digital PDFs (fast & pixel-accurate for red-box cropping),
    and explicitly flags scanned image-only pages instead of silently dropping them.
    """
    sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
    fragments: dict[str, DocumentFragment] = {}
    scanned_pages: list[int] = []

    with fitz.open(pdf_path) as pdf:
        total_pages = len(pdf)
        target_pages = parse_page_range(page_range, total_pages)

        for page_no in target_pages:
            page = pdf[page_no - 1]
            rect = page.rect
            img_w = int(round(rect.width))
            img_h = int(round(rect.height))

            blocks = page.get_text("blocks")  # (x0, y0, x1, y1, text, block_no, block_type)
            text_blocks = [b for b in blocks if b[6] == 0 and str(b[4] or "").strip()]
            total_chars = sum(len(str(b[4]).strip()) for b in text_blocks)

            if total_chars < 20:
                scanned_pages.append(page_no)
                frag_id = f"{source_id}:p{page_no:03d}:r000"
                fragments[frag_id] = DocumentFragment(
                    fragment_id=frag_id,
                    doc_id=doc_id,
                    source_id=source_id,
                    pdf_page=page_no,
                    printed_page=None,
                    region_id="r000",
                    label="scanned_page",
                    bbox=[0.0, 0.0, float(img_w), float(img_h)],
                    image_width=img_w,
                    image_height=img_h,
                    raw_text="",
                    normalized_text="",
                    ocr_warnings=["该页为扫描/纯图片页且当前未连接本地 MiniCPM-OCR 服务，请启动 MiniCPM-OCR 后重跑该页"],
                )
                continue

            # Detect printed page number near bottom of page
            printed_page: Optional[int] = None
            for b in sorted(text_blocks, key=lambda x: x[1], reverse=True)[:3]:
                if b[1] > img_h * 0.82:
                    m = _PRINTED_PAGE_RE.search(str(b[4]).strip())
                    if m:
                        val = m.group(1) or m.group(2)
                        if val:
                            printed_page = int(val)
                            break

            rules = _horizontal_rules(page)
            for order, b in enumerate(sorted(text_blocks, key=lambda x: (round(x[1] / 10), x[0]))):
                raw_text = str(b[4]).strip()
                if not raw_text:
                    continue
                norm_text, notes, warnings = normalize_ocr_text(raw_text)
                region_id = f"r{order:03d}"
                frag_id = f"{source_id}:p{page_no:03d}:{region_id}"
                # Short text low on the page is a page number only if it reads like one ("12", "第3页 共9页");
                # a clause heading such as "2.★付款方式" can sit just as low.
                looks_like_page_no = bool(_PRINTED_PAGE_RE.search(raw_text)) or not re.search(
                    r"[\u4e00-\u9fff]", raw_text
                )
                in_footer_zone = b[1] > img_h * 0.86 and len(raw_text) <= 18
                label = "number" if in_footer_zone and looks_like_page_no else "text"
                fragments[frag_id] = DocumentFragment(
                    fragment_id=frag_id,
                    doc_id=doc_id,
                    source_id=source_id,
                    pdf_page=page_no,
                    printed_page=printed_page,
                    region_id=region_id,
                    label=label,
                    bbox=[float(b[0]), float(b[1]), float(b[2]), float(b[3])],
                    image_width=img_w,
                    image_height=img_h,
                    raw_text=raw_text,
                    normalized_text=norm_text,
                    normalization_notes=notes,
                    ocr_warnings=warnings,
                    row_band=_row_band([b[0], b[1], b[2], b[3]], rules, img_h) if rules else [],
                )

    summary = f"用户上传招标文件（共 {total_pages} 页，本次解析 {len(target_pages)} 页，切分 {len(fragments)} 个定位区域"
    if scanned_pages:
        summary += f"，其中 {len(scanned_pages)} 页为扫描页待 OCR"
    summary += "）"

    doc_rec = DocumentRecord(
        doc_id=doc_id,
        role="tender",
        name=pdf_path.name,
        source_id=source_id,
        version=1,
        sha256=sha,
        is_synthetic=False,
        page_count=total_pages,
        summary=summary,
    )
    return doc_rec, fragments, scanned_pages


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _clean_clause_title(text: str, seq: int) -> str:
    line = re.sub(r"\s+", " ", text).strip()
    # Extract title before first colon if present (e.g. "1）门诊费用统计：..."); an ASCII colon between digits is a
    # ratio ("对比度不低于10000:1"), not a label.
    m = re.match(
        r"^[▲★]?\s*(?:[（(]?\d{1,3}[)）\.、]\s*)?[▲★\*]?\s*((?:[^：:。；;]|(?<=\d):(?=\d)){2,26}?)(?:：|:(?!\d))", line
    )
    if m:
        return m.group(1).strip()
    stripped = re.sub(r"^[▲★]?\s*(?:[（(]?\d{1,3}[)）\.、])?\s*[▲★\*]?\s*", "", line)
    return stripped[:20] + ("…" if len(stripped) > 20 else "") or f"技术条款 {seq}"


def _is_marked_heading(frag: DocumentFragment) -> bool:
    text = frag.normalized_text.strip()
    first, _, rest = text.partition("\n")
    # A label wrapped inside its ruled cell ("▲交货时间和" / "交货地点") is still one label.
    wrapped_label = bool(frag.row_band) and not any(
        _MARK_RE.search(ln) or _NUMBERED_CLAUSE_RE.match(ln.strip()) for ln in rest.splitlines()
    )
    return (
        bool(_MARK_RE.search(first))
        and ("\n" not in text or wrapped_label)
        and len(_squash(text)) <= _SHORT_HEADING_MAX
        and not _MARK_EXPLANATION_RE.search(text)
    )


class _Continuation(NamedTuple):
    """Text a short marked heading borrows. ``label_tail`` are the heading cell's own wrapped lines;
    ``ruled_row`` means heading and body share one ruled table row, so they form a single clause."""

    body: list[DocumentFragment]
    label_tail: list[DocumentFragment]
    ruled_row: bool


def _heading_continuations(fragments: dict[str, DocumentFragment]) -> dict[str, _Continuation]:
    """Pair each short marked heading with the text that carries its content.

    Tender tables put "▲质保期" in a left cell and the clause in the right cell; numbered headings
    ("1.★服务期限") put it on the next line. In a ruled table the whole right-hand cell of the same
    row is the clause. Without ruling, prefer the same-line cell to the right, else the next line
    directly below in the same column; candidates that are themselves numbered or marked are
    separate clauses there and are never borrowed.
    """
    by_page: dict[int, list[DocumentFragment]] = {}
    # Number-like lines inside a ruled row ("≥3000", a lone ")") are cell content, not page numbers.
    in_rows: dict[int, list[DocumentFragment]] = {}
    for frag in fragments.values():
        if frag.label == "text" and len(frag.bbox) == 4:
            by_page.setdefault(frag.pdf_page, []).append(frag)
        if frag.label in {"text", "number"} and len(frag.bbox) == 4 and len(frag.row_band) == 2:
            in_rows.setdefault(frag.pdf_page, []).append(frag)

    def standalone(f: DocumentFragment) -> bool:
        t = f.normalized_text.strip()
        return bool(_MARK_RE.search(t) or _NUMBERED_CLAUSE_RE.match(t))

    def same_band(a: DocumentFragment, b: DocumentFragment) -> bool:
        return (
            len(a.row_band) == 2
            and len(b.row_band) == 2
            and abs(a.row_band[0] - b.row_band[0]) <= 1.5
            and abs(a.row_band[1] - b.row_band[1]) <= 1.5
        )

    def chain_below(h: DocumentFragment, candidates: list[DocumentFragment], line_h: float) -> list[DocumentFragment]:
        # Lines hanging directly under h, one after another, up to the first gap or new clause.
        chain: list[DocumentFragment] = []
        edge = h.bbox[3]
        prev = h
        for f in sorted(candidates, key=lambda f: f.bbox[1]):
            if f.bbox[1] < h.bbox[3] - 1:
                continue
            prev_line = prev.normalized_text.strip().rsplit("\n", 1)[-1].strip()
            if f.bbox[1] - edge > 1.5 * line_h or (
                standalone(f) and not _wrapped_figure(prev_line, f.normalized_text.strip())
            ):
                break
            chain.append(f)
            edge = f.bbox[3]
            prev = f
        return chain

    out: dict[str, _Continuation] = {}
    for page_frags in by_page.values():
        for h in page_frags:
            if not _is_marked_heading(h):
                # A ruled cell whose lines are separate text blocks: a marked clause opens the block's
                # last line (the block may have fused with the neighbouring cell, "深度模式\n▲能够针对复杂")
                # and, left unterminated, runs on down that cell.
                text = h.normalized_text.strip()
                last = text.rsplit("\n", 1)[-1].strip()
                if (
                    len(h.row_band) == 2
                    and _MARK_RE.search(last)
                    and (last[:1] in "★▲" or _NUMBERED_CLAUSE_RE.match(last))
                    and last[-1] not in "。；;"
                    and not _MARK_EXPLANATION_RE.search(last)
                ):
                    hx0, _, hx1, _ = h.bbox
                    cell = [
                        f
                        for f in in_rows.get(h.pdf_page, [])
                        if f is not h and same_band(f, h) and hx0 - 2 <= f.bbox[0] < hx1
                    ]
                    # The fused block's lines may sit side by side, so its height says nothing about
                    # line spacing: use the cell's own lines.
                    heights = sorted(f.bbox[3] - f.bbox[1] for f in cell)
                    tail = chain_below(h, cell, max(1.0, heights[len(heights) // 2])) if cell else []
                    if tail:
                        out[h.fragment_id] = _Continuation([], tail, True)
                continue
            hx0, hy0, hx1, hy1 = h.bbox
            h_height = max(1.0, hy1 - hy0)
            if len(h.row_band) == 2:
                row = [f for f in in_rows.get(h.pdf_page, []) if f is not h and same_band(f, h)]
                # The heading's own cell: lines overlapping its column. Its wrapped tail ("交货时间和"
                # / "交货地点") must hang directly below it; anything else in that column means the
                # "row" is really several rows inside an outer border, so the ruling is not trusted.
                column = sorted(
                    (f for f in row if f.bbox[0] < hx1 - 2 and f.bbox[2] > hx0 + 2),
                    key=lambda f: f.bbox[1],
                )
                tail: list[DocumentFragment] = []
                edge = hy1
                for f in column:
                    if f.bbox[1] >= hy0 and f.bbox[1] - edge <= 1.5 * h_height and not standalone(f):
                        tail.append(f)
                        edge = f.bbox[3]
                body = [f for f in row if f.bbox[0] >= hx1 - 2 and not _MARK_RE.search(f.normalized_text)]
                if body and len(tail) == len(column):
                    out[h.fragment_id] = _Continuation(
                        sorted(body, key=lambda f: (f.bbox[1], f.bbox[0])), tail, True
                    )
                    continue
                if not body and tail and len(tail) == len(column):
                    # The mark opens the row's last cell, whose lines are separate text blocks: the
                    # clause is the whole cell.
                    out[h.fragment_id] = _Continuation([], tail, True)
                    continue
            right = [
                f
                for f in page_frags
                if f is not h
                and f.bbox[0] >= hx1 - 2
                and min(hy1, f.bbox[3]) - max(hy0, f.bbox[1]) >= 0.5 * h_height
                and not standalone(f)
            ]
            if right:
                out[h.fragment_id] = _Continuation([min(right, key=lambda f: f.bbox[0])], [], False)
                continue
            below = [
                f
                for f in page_frags
                if f is not h
                and 0 <= f.bbox[1] - hy1 + 1 <= 2.5 * h_height
                and abs(f.bbox[0] - hx0) <= 3 * h_height
                and not standalone(f)
            ]
            if below:
                out[h.fragment_id] = _Continuation([min(below, key=lambda f: f.bbox[1])], [], False)
    return out


def extract_requirements_from_uploaded_fragments(
    fragments: dict[str, DocumentFragment],
    source_id: str,
    *,
    max_items: int = 50,
    processing_warnings: Optional[list[str]] = None,
    triangle_rule: Any = _UNSET,
) -> dict[str, RequirementItem]:
    """Deterministically extract requirement items directly bound to verified PDF fragments.

    triangle_rule: find_triangle_rule() over the whole tender; looked up in these fragments if not given.
    """
    warnings = processing_warnings if processing_warnings is not None else []
    reqs: dict[str, RequirementItem] = {}
    seq = 0
    # Appended 节能产品政府采购品目清单 pages: their ★ marks catalogue items, not tender clauses.
    catalog_hits: dict[int, int] = {}
    for frag in fragments.values():
        catalog_hits[frag.pdf_page] = catalog_hits.get(frag.pdf_page, 0) + len(
            _CATALOG_LINE_RE.findall(frag.normalized_text)
        )
    catalog_pages = {page for page, hits in catalog_hits.items() if hits >= 3}
    continuations = _heading_continuations(fragments)
    if triangle_rule is _UNSET:
        triangle_rule = find_triangle_rule(fragments)
    triangle_substantive = bool(triangle_rule and triangle_rule.substantive)
    # label_tail lines are glued in whole, so they are always consumed; a body cell longer than
    # _CONTINUATION_MAX is only quoted (truncated) and still stands as its own clause.
    borrowed = {f.fragment_id for cont in continuations.values() for f in cont.label_tail} | {
        f.fragment_id
        for cont in continuations.values()
        for f in cont.body
        if len(f.normalized_text.strip()) <= _CONTINUATION_MAX
    }

    for frag in fragments.values():
        if frag.label in {"number", "header", "footer"}:
            continue
        if frag.fragment_id in borrowed:
            continue
        if frag.label == "scanned_page":
            if len(reqs) >= max_items:
                warnings.append(f"招标条款达到 {max_items} 条上限，后续条款未解析；当前结果不是完整条款清单。")
                return reqs
            seq += 1
            rid = f"UP-R{seq:03d}"
            reqs[rid] = RequirementItem(
                req_id=rid,
                source_id=source_id,
                original_no=rid,
                title=f"第{frag.pdf_page}页（扫描页待OCR）",
                category="扫描页待解析",
                origin="uploaded_pdf",
                raw_text=f"PDF 第 {frag.pdf_page} 页为纯图片扫描页，需连接本地 MiniCPM-OCR 1.0 识别后提取条款。",
                fragment_ids=[frag.fragment_id],
                pdf_pages=[frag.pdf_page],
                printed_pages=[frag.printed_page],
                source_status=SourceStatus.OCR_WARNING,
                source_binding_notes=list(frag.ocr_warnings),
            )
            continue

        # Split multi-clause blocks cleanly when numbered items appear on separate lines
        text = frag.normalized_text.strip()
        if len(text) < 16 and not _MARK_RE.search(text) and not _SPEC_COMPARE_RE.search(text):
            continue
        cont = continuations.get(frag.fragment_id)
        conts: list[DocumentFragment] = []
        if cont:
            conts = cont.label_tail + cont.body
            if cont.ruled_row and _is_marked_heading(frag):
                text = text.replace("\n", "")
            text += "".join(f.normalized_text.strip() for f in cont.label_tail)
            body = "".join(f.normalized_text.strip()[:_CONTINUATION_MAX] for f in cont.body)
            # One ruled row is one clause, and a bare label ("▲3.14.3") always owns the text after it:
            # glue them so a numbered first line ("1.配备…") does not split off as an unmarked clause.
            bare_label = not re.sub(r"[★▲\*\s\d（）()、.．:：;；]", "", text)
            text += (" " if cont.ruled_row or bare_label else "\n") + body

        chunks: list[str] = []
        buf: list[str] = []
        carry = ""
        for ln in (raw_ln.strip() for raw_ln in text.splitlines()):
            # "…支持热插拔；▲" + "4、支持硬件数据调零": a mark after the clause terminator opens the next
            # clause. A mark with no terminator before it ("…不低于80KHz▲") trails its own clause.
            if carry and ln:
                ln, carry = carry + ln, ""
            if len(ln) > 1 and ln[-1] in "★▲" and ln[-2] in "；;。":
                ln, carry = ln[:-1], ln[-1]
            if not ln:
                # A blank line separates table rows / paragraphs: never glue across it.
                if buf:
                    chunks.append("".join(buf))
                    buf = []
                continue
            wrapped = bool(buf) and _wrapped_figure(buf[-1], ln)
            if (_NUMBERED_CLAUSE_RE.match(ln) or ln[0] in "★▲") and buf and not wrapped:
                chunks.append("".join(buf))
                buf = [ln]
            else:
                buf.append(ln)
        if carry:
            buf.append(carry)
        if buf:
            chunks.append("".join(buf))

        for chunk in chunks:
            looks_numbered = bool(_NUMBERED_CLAUSE_RE.match(chunk))
            # Marks left after removing explanations ("以上▲内容需提供检测报告") are applied to this clause.
            applied = "" if frag.pdf_page in catalog_pages else _MARK_EXPLANATION_RE.sub("", chunk)
            # A ★/▲ applied to a clause is never dropped for being short ("▲质保期", "(2)★厢体容积≥10m3").
            marked = bool(_MARK_RE.search(applied))
            marked_body = len(re.sub(r"[★▲\*\s\d（）()、.．:：;；]", "", chunk)) >= 2
            # Short numbered parameter lines ("2、★亮度:≥3400 流明;") are real requirements.
            short_spec = looks_numbered and len(chunk) >= 8 and bool(_SPEC_COMPARE_RE.search(chunk))
            if len(chunk) < 18 and not short_spec and not (marked and marked_body):
                continue
            # A section heading ("二、采购标的需满足的质量、安全、技术规格、物理特性等要求") is not a clause.
            if _SECTION_HEADING_RE.match(chunk) and not marked and not _SPEC_COMPARE_RE.search(chunk):
                continue
            has_hint = any(k in chunk for k in _REQUIREMENT_HINT_KEYWORDS)
            if not (looks_numbered or has_hint):
                continue
            # Skip table-of-contents lines with dots
            if "……" in chunk or "...." in chunk:
                continue

            if len(reqs) >= max_items:
                warnings.append(f"招标条款达到 {max_items} 条上限，后续条款未解析；当前结果不是完整条款清单。")
                return reqs
            seq += 1
            rid = f"UP-R{seq:03d}"
            hit_lines = [
                j for j, line in enumerate(frag.ocr_warning_lines) if _squash(line) in _squash(chunk)
            ]
            chunk_warned = bool(frag.ocr_warnings) and (not frag.ocr_warning_lines or bool(hit_lines))
            highlight = (
                frag.ocr_warning_line_bboxes[hit_lines[0]]
                if chunk_warned and hit_lines and hit_lines[0] < len(frag.ocr_warning_line_bboxes)
                else []
            )
            is_tri = "▲" in applied
            is_mand = "★" in applied or "无效投标" in chunk or "否决" in chunk or (is_tri and triangle_substantive)

            numeric_spec = warranty_spec(chunk)

            reqs[rid] = RequirementItem(
                req_id=rid,
                source_id=source_id,
                original_no=rid,
                title=_clean_clause_title(chunk, seq),
                category="核心参数" if is_tri else ("实质性条款" if is_mand else "技术/业务要求"),
                origin="uploaded_pdf",
                is_triangle=is_tri,
                is_mandatory=is_mand,
                raw_text=chunk,
                numeric_spec=numeric_spec,
                required_materials=required_proofs(chunk),
                fragment_ids=[frag.fragment_id, *(f.fragment_id for f in conts)],
                pdf_pages=[frag.pdf_page],
                printed_pages=[frag.printed_page],
                source_status=SourceStatus.OCR_WARNING if chunk_warned else SourceStatus.BOUND,
                source_binding_notes=(
                    list(frag.ocr_warnings)
                    if chunk_warned
                    else [f"从上传PDF第{frag.pdf_page}页区域 {frag.fragment_id} 直接绑定"]
                ),
                ocr_highlight_bbox=list(highlight),
            )

    # Fallback if a very short PDF had no numbered clauses
    if not reqs:
        for frag in fragments.values():
            if frag.label == "text" and len(frag.normalized_text.strip()) >= 12:
                if len(reqs) >= 15:
                    warnings.append("短文档兜底抽取达到 15 条上限，后续文本未解析；当前结果不是完整条款清单。")
                    break
                seq += 1
                rid = f"UP-R{seq:03d}"
                reqs[rid] = RequirementItem(
                    req_id=rid,
                    source_id=source_id,
                    original_no=rid,
                    title=_clean_clause_title(frag.normalized_text, seq),
                    category="待确认条目",
                    origin="uploaded_pdf",
                    raw_text=frag.normalized_text.strip(),
                    required_materials=required_proofs(frag.normalized_text.strip()),
                    numeric_spec=warranty_spec(frag.normalized_text.strip()),
                    fragment_ids=[frag.fragment_id],
                    pdf_pages=[frag.pdf_page],
                    printed_pages=[frag.printed_page],
                    source_status=SourceStatus.BOUND,
                    source_binding_notes=[f"从上传PDF第{frag.pdf_page}页原文块提取"],
                )

    return reqs


def extract_company_facts_from_uploaded_doc(
    filename: str,
    content: bytes,
    doc_id: str,
    requirements: dict[str, RequirementItem],
    *,
    default_bidder: str,
    default_model: str,
    gateway: Optional[LocalMiniCPMGateway] = None,
    use_llm: bool = False,
    processing_warnings: Optional[list[str]] = None,
    use_ocr: bool = True,
    max_ocr_pages: int = 6,
    reading_log: Optional[dict[str, Any]] = None,
) -> tuple[list[CompanyFact], str]:
    """Parse an uploaded company file (.json / .docx / .pdf / image / .txt / .md) into CompanyFacts.

    Every page is read (scanned pages and images through MiniCPM-OCR) and, for each requirement, the
    closest passages of the whole file become facts that remember their page. `use_llm` is accepted
    for API compatibility: the model no longer extracts facts from a truncated copy of the text.
    """
    warnings = processing_warnings if processing_warnings is not None else []
    ext = Path(filename).suffix.lower()

    # 1. Structured JSON package
    if ext == ".json":
        try:
            parsed = json.loads(content.decode("utf-8", errors="ignore"))
            if isinstance(parsed, dict) and isinstance(parsed.get("facts"), list):
                facts = []
                for raw_f in parsed["facts"]:
                    fid = raw_f.get("fact_id") or f"FACT-UP-{uuid4().hex[:6]}"
                    facts.append(
                        CompanyFact(
                            **{
                                **raw_f,
                                "fact_id": fid,
                                "doc_id": doc_id,
                                "doc_name": filename,
                                "doc_version": int(raw_f.get("doc_version") or 2),
                                "is_synthetic": bool(raw_f.get("is_synthetic", False)),
                                "model_explicit": bool(raw_f.get("model_explicit", bool(raw_f.get("product_model")))),
                            }
                        )
                    )
                if facts:
                    return facts, "structured_json_ingest"
        except Exception:
            pass

    # 2. Read every page (scanned pages / images through MiniCPM-OCR), each passage with its page.
    reading = read_company_document(
        filename,
        content,
        doc_id=doc_id,
        gateway=gateway,
        use_ocr=use_ocr,
        max_ocr_pages=max_ocr_pages,
        warnings=warnings,
    )
    if reading_log is not None:
        reading_log.update(
            page_count=reading.page_count,
            ocr_pages=reading.ocr_pages,
            unread_pages=reading.unread_pages,
            passages=len(reading.passages),
            ocr=reading.ocr_report.as_details() if reading.ocr_report else None,
        )
    if not reading.passages:
        return [], "empty_document"

    # A document that names exactly one model (a test report's header) is about that model: a passage
    # further down giving only a figure still belongs to it. Models the tender itself cites do not count.
    tender_text = " ".join(r.raw_text for r in requirements.values())
    doc_models: dict[str, tuple[str, Any]] = {}
    for psg in reading.passages:
        for tok in sorted(model_tokens(psg.text, ignore=tender_text)):
            doc_models.setdefault(tok.casefold().replace(" ", ""), (tok, psg))
    doc_model = next(iter(doc_models.values())) if len(doc_models) == 1 else None

    # 3. For each requirement, the closest passages from the whole document (no length cut-off).
    facts: list[CompanyFact] = []
    for rid, hits in retrieve_passages(requirements, reading.passages).items():
        for score, psg in hits:
            para = psg.text
            material_types: list[str] = []
            if "合同" in para:
                material_types.append("contract")
            if "验收" in para:
                material_types.append("acceptance")
            if "首款发票" in para or "发票" in para:
                material_types.append("first_invoice")
            if "查验" in para:
                material_types.append("invoice_lookup")

            metric_val, metric_unit = fact_period(para) or (None, None)
            actor_role = "affiliate" if "关联公司" in para or "关联研究院" in para else "bidder"
            # Not "Wi-Fi", a standard number or the clause id the paragraph cites (UP-R001).
            found_model = first_model(para)
            if psg.page is not None:
                hint = f"第{psg.page}页" + ("（MiniCPM-OCR 识别）" if psg.source == "ocr" else "")
            else:
                hint = f"第{psg.index + 1}段"
            extra: dict[str, Any] = {"authorized_by_company": ("授权" in para or "承诺函" in para or "公章" in para)}
            if not found_model and doc_model is not None and wants_judgement(requirements[rid]):
                found_model, model_psg = doc_model
                extra["doc_model"] = {"model": found_model, "quote": model_psg.text, "page": model_psg.page}
                where = f"第{model_psg.page}页" if model_psg.page is not None else f"第{model_psg.index + 1}段"
                hint += f"（型号见本文件{where}）"
            facts.append(
                CompanyFact(
                    fact_id=f"FACT-UP-{doc_id}-{rid}-{psg.index:02d}",
                    doc_id=doc_id,
                    doc_name=filename,
                    doc_version=2,
                    actor_role=actor_role,
                    actor_name=default_bidder,
                    product_model=found_model or default_model,
                    model_explicit=bool(found_model),
                    target_req_ids=[rid],
                    summary=para[:160],
                    actual_response_spec=para,
                    metric_value=metric_val,
                    metric_unit=metric_unit,
                    extra_metrics=extra,
                    material_types=material_types,
                    evidence_page_hint=hint,
                    raw_excerpt=para[:260],
                    source_page=psg.page,
                    source_bbox=psg.bbox,
                    source_kind=psg.source,
                    ocr_warnings=psg.ocr_warnings,
                    retrieval_score=score,
                    is_synthetic=False,
                )
            )

    engine = f"deterministic_{ext.lstrip('.') or 'text'}_retrieval"
    if reading.ocr_pages:
        engine = "minicpm_ocr_1.0+" + engine
    return facts, engine
