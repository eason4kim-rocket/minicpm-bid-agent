"""Company evidence documents: read every page, then find the passages each requirement needs.

Reading: a PDF page with a text layer is read from it; a page without one (a scan) and an uploaded
photo or scan image (.png/.jpg) go through the same live MiniCPM-OCR 1.0 loop as scanned tender
pages. Every passage keeps the file, the page and the box it came from, so the original can be
opened at that spot. A page that could not be read is reported, never skipped silently.

Retrieval: for each requirement the whole company text is ranked, and the best few passages are
kept. Character bigrams are weighted by how rare they are across the tender's own requirements, so
words every clause shares ("投标人", "提供", "要求") count for little and the clause's subject counts
for a lot.
"""

from __future__ import annotations

import io
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import fitz
from docx import Document as DocxDocument
from PIL import Image, ImageOps

from .live_ocr import LiveOcrReport, recognize_scanned_pages
from .models import RequirementItem

IMAGE_EXTS = {".png", ".jpg", ".jpeg"}
PAGED_EXTS = {".pdf", *IMAGE_EXTS}
SCANNED_MIN_CHARS = 20  # the tender side uses the same cut-off
_IMAGE_MAX_SIDE = 1600  # phone photos are shrunk so the 2x OCR raster stays a sane size
_PASSAGE_MAX = 240
_MIN_PASSAGE = 12
_SENTENCE_END = "。；;!?！？"
RETRIEVAL_TOP_K = 3
RETRIEVAL_MIN_SCORE = 0.25  # weighted overlap; tuned so a generic commitment matches nothing
_QUERY_CHARS = 300


@dataclass
class Passage:
    index: int
    text: str
    page: Optional[int] = None  # 1-based page of a PDF or image; None for .docx/.txt/.md
    bbox: Optional[list[float]] = None  # [x0, y0, x1, y1] in PDF points on that page
    source: str = "text"  # text | ocr
    ocr_warnings: list[str] = field(default_factory=list)


@dataclass
class CompanyReading:
    passages: list[Passage]
    page_count: int = 0
    ocr_pages: list[int] = field(default_factory=list)
    unread_pages: list[int] = field(default_factory=list)
    ocr_report: Optional[LiveOcrReport] = None


def image_to_pdf_bytes(content: bytes) -> bytes:
    """A one-page PDF of an uploaded image (EXIF-rotated, long side capped). Deterministic, so the
    page rendered later for "open the original" has the same coordinates OCR used."""
    img = ImageOps.exif_transpose(Image.open(io.BytesIO(content))).convert("RGB")
    img.thumbnail((_IMAGE_MAX_SIDE, _IMAGE_MAX_SIDE))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    with fitz.open(stream=buf.getvalue(), filetype="png") as pic:
        return pic.convert_to_pdf()


def company_pdf_bytes(filename: str, content: bytes) -> Optional[bytes]:
    """The PDF view of a paged company file (PDF as is, image converted); None for other types."""
    ext = Path(filename).suffix.lower()
    if ext == ".pdf":
        return content
    if ext in IMAGE_EXTS:
        return image_to_pdf_bytes(content)
    return None


_WRAP_FRACTION = 0.85
# "X H - T Y - V 2 . 0", "I P 6 5": OCR of letter-spaced print. Three or more single characters
# separated by single spaces are one token.
_SPACED_RUN_RE = re.compile(r"(?<![A-Za-z0-9])(?:[A-Za-z0-9.\-/] ){2,}[A-Za-z0-9.\-/](?![A-Za-z0-9])")


def unspace_letters(text: str) -> str:
    return _SPACED_RUN_RE.sub(lambda m: m.group(0).replace(" ", ""), text)


def _pages_zh(pages: list[int]) -> str:
    return "、".join(str(p) for p in pages)


def _joiner(left: str, right: str, wrapped: bool) -> str:
    """Chinese text that ran to the margin wrapped mid-sentence: join with nothing. Anything else
    (a shorter line that ended on purpose, a Latin word or number at the seam) keeps a space, which
    retrieval and quote checks ignore anyway."""
    if wrapped and left and right and not left[-1].isascii() and not right[0].isascii():
        return ""
    return " "


def _union(a: Optional[list[float]], b: Optional[list[float]]) -> Optional[list[float]]:
    if a is None:
        return list(b) if b else None
    if b is None:
        return a
    return [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]


def split_passages(
    lines: list[tuple[str, Optional[list[float]], list[str]]],
    *,
    page: Optional[int],
    source: str,
    start_index: int,
) -> list[Passage]:
    """Merge wrapped lines into sentence-sized passages. A table row ("a | b") stays on its own."""
    out: list[Passage] = []
    buf = ""
    prev_len = 0
    box: Optional[list[float]] = None
    warns: list[str] = []
    width = max((len(t.strip()) for t, _, _ in lines), default=0)

    def flush() -> None:
        nonlocal buf, box, warns
        if len(buf) >= _MIN_PASSAGE:
            out.append(
                Passage(
                    index=start_index + len(out),
                    text=buf,
                    page=page,
                    bbox=box,
                    source=source,
                    ocr_warnings=list(dict.fromkeys(warns)),
                )
            )
        buf, box, warns = "", None, []

    for text, bbox, line_warns in lines:
        line = text.strip()
        if not line:
            continue
        if "|" in line:
            flush()
            buf, box, warns = line, (list(bbox) if bbox else None), list(line_warns)
            flush()
            continue
        if buf and (buf[-1] in _SENTENCE_END or len(buf) + len(line) > _PASSAGE_MAX):
            flush()
        buf = buf + _joiner(buf, line, prev_len >= _WRAP_FRACTION * width) + line if buf else line
        prev_len = len(line)
        box = _union(box, bbox)
        warns.extend(line_warns)
    flush()
    return out


def _text_layer_lines(page: fitz.Page) -> list[tuple[str, Optional[list[float]], list[str]]]:
    """Each printed line with its own box, so "open the original" frames the cited sentence only."""
    lines: list[tuple[str, Optional[list[float]], list[str]]] = []
    for block in page.get_text("dict").get("blocks", []):
        if block.get("type") != 0:
            continue
        for ln in block.get("lines", []):
            text = "".join(span.get("text", "") for span in ln.get("spans", []))
            if text.strip():
                lines.append((text, [float(v) for v in ln["bbox"]], []))
    return lines


_IMAGE_PAGE_TEXT_MAX = 80  # a stamped header/footer over a scan, not real content
_IMAGE_PAGE_COVER = 0.5


def _is_scanned(page: fitz.Page, lines: list[tuple[str, Optional[list[float]], list[str]]]) -> bool:
    chars = sum(len(re.sub(r"\s+", "", t)) for t, _, _ in lines)
    if chars < SCANNED_MIN_CHARS:
        return True
    if chars > _IMAGE_PAGE_TEXT_MAX:
        return False
    # A short text layer (scanner app stamp, printed header) over a page-sized image: the image is the content.
    area = abs(page.rect.width * page.rect.height) or 1.0
    covered = 0.0
    for info in page.get_image_info():
        r = fitz.Rect(info["bbox"]) & page.rect
        covered = max(covered, abs(r.width * r.height))
    return covered / area >= _IMAGE_PAGE_COVER


def read_company_document(
    filename: str,
    content: bytes,
    *,
    doc_id: str,
    gateway: Any = None,
    use_ocr: bool = True,
    max_ocr_pages: int = 6,
    warnings: Optional[list[str]] = None,
) -> CompanyReading:
    """Read a company file into located passages. Scanned pages/images go through MiniCPM-OCR."""
    warns = warnings if warnings is not None else []
    name = Path(filename).name
    ext = Path(filename).suffix.lower()

    if ext not in PAGED_EXTS:
        if ext == ".docx":
            doc = DocxDocument(io.BytesIO(content))
            raw: list[str] = [p.text for p in doc.paragraphs]
            for tbl in doc.tables:
                for row in tbl.rows:
                    cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                    raw.append(" | ".join(dict.fromkeys(c for c in cells if c)))
        else:
            raw = content.decode("utf-8", errors="ignore").splitlines()
        # Paragraph files: every paragraph is its own unit (no page to wrap across).
        passages: list[Passage] = []
        for text in raw:
            passages.extend(split_passages([(text, None, [])], page=None, source="text", start_index=len(passages)))
        return CompanyReading(passages=passages)

    try:
        pdf_bytes = company_pdf_bytes(filename, content)
    except Exception as exc:  # unreadable image / damaged file
        warns.append(f"企业资料《{name}》无法打开（{type(exc).__name__}），未读取任何内容。")
        return CompanyReading(passages=[])

    texts: dict[int, list[tuple[str, Optional[list[float]], list[str]]]] = {}
    scanned: list[int] = []
    with fitz.open(stream=pdf_bytes, filetype="pdf") as pdf:
        page_count = len(pdf)
        for page_no in range(1, page_count + 1):
            page = pdf[page_no - 1]
            lines = _text_layer_lines(page) if ext == ".pdf" else []
            if _is_scanned(page, lines):
                scanned.append(page_no)
            else:
                texts[page_no] = lines

    reading = CompanyReading(passages=[], page_count=page_count)
    ocr_lines: dict[int, list[tuple[str, Optional[list[float]], list[str]]]] = {}
    if scanned:
        kind = "图片" if ext in IMAGE_EXTS else f"{len(scanned)} 个扫描页（第 {_pages_zh(scanned)} 页）"
        offline = ""
        if not use_ocr:
            offline = "本次未启用实时 OCR"
        elif gateway is None or not gateway.health_status()["ocr"]["online"]:
            offline = "未检测到本地 MiniCPM-OCR 服务"
        if offline:
            reading.unread_pages = list(scanned)
            warns.append(f"企业资料《{name}》含{kind}，{offline}，这些内容未读取，相关条款不会匹配到它。")
        else:
            frags, report = recognize_scanned_pages(
                pdf_bytes,
                scanned,
                doc_id=doc_id,
                source_id=f"company-{doc_id}",
                gateway=gateway,
                max_pages=max_ocr_pages,
            )
            reading.ocr_report = report
            reading.ocr_pages = list(report.pages)
            reading.unread_pages = [p for p in scanned if p not in report.pages]
            if reading.unread_pages:
                warns.append(
                    f"企业资料《{name}》第 {_pages_zh(reading.unread_pages)} 页为扫描页，本轮 OCR 未识别（页数上限或服务中断），"
                    "这些页的内容未读取。"
                )
            for frag in sorted(frags.values(), key=lambda f: (f.pdf_page, f.region_id)):
                if frag.label == "number":
                    continue
                for line in unspace_letters(frag.normalized_text).splitlines():
                    ocr_lines.setdefault(frag.pdf_page, []).append((line, list(frag.bbox), list(frag.ocr_warnings)))

    for page_no in range(1, page_count + 1):
        if page_no in texts:
            lines, source = texts[page_no], "text"
        elif page_no in ocr_lines:
            lines, source = ocr_lines[page_no], "ocr"
        else:
            continue
        reading.passages.extend(
            split_passages(lines, page=page_no, source=source, start_index=len(reading.passages))
        )
    return reading


def _bigrams(text: str) -> set[str]:
    cleaned = re.sub(r"[^一-鿿A-Za-z0-9]+", "", text or "").lower()
    return {cleaned[i : i + 2] for i in range(len(cleaned) - 1)}


def requirement_query(req: RequirementItem) -> str:
    return f"{req.title} {req.raw_text[:_QUERY_CHARS]}"


def retrieve_passages(
    requirements: dict[str, RequirementItem],
    passages: list[Passage],
    *,
    top_k: int = RETRIEVAL_TOP_K,
    min_score: float = RETRIEVAL_MIN_SCORE,
) -> dict[str, list[tuple[float, Passage]]]:
    """For each requirement, the best passages (score, passage), best first.

    A passage that names the requirement id (UP-R001) always counts (score 1.0+). Otherwise the score
    is the weighted bigram overlap divided by the smaller side's weight; weights are BM25-style IDF over
    the requirements, so a bigram shared by most clauses is nearly free.
    """
    if not requirements or not passages:
        return {}
    req_grams = {rid: _bigrams(requirement_query(r)) for rid, r in requirements.items()}
    n = len(req_grams)
    df: dict[str, int] = {}
    for grams in req_grams.values():
        for g in grams:
            df[g] = df.get(g, 0) + 1

    def weight(g: str) -> float:
        d = df.get(g, 0)
        return math.log((n - d + 0.5) / (d + 0.5) + 1.0)

    p_grams = [_bigrams(p.text) for p in passages]
    # A passage that names clause ids answers those clauses only (a supplement written "针对HN-T013：…").
    p_named = [{r for r in requirements if r in p.text} for p in passages]
    p_weight = [sum(weight(g) for g in grams) for grams in p_grams]

    out: dict[str, list[tuple[float, Passage]]] = {}
    for rid, q in req_grams.items():
        q_weight = sum(weight(g) for g in q)
        scored: list[tuple[float, int]] = []
        for i, p in enumerate(passages):
            if rid in p_named[i]:
                scored.append((1.0 + 1.0 / (1 + i), i))
                continue
            if p_named[i]:
                continue
            grams = p_grams[i]
            if len(grams) < 6 or not q_weight:
                continue
            shared = sum(weight(g) for g in q & grams)
            score = shared / max(1e-9, min(q_weight, p_weight[i]))
            if score >= min_score:
                scored.append((score, i))
        if scored:
            scored.sort(key=lambda t: (-t[0], t[1]))
            out[rid] = [(round(s, 4), passages[i]) for s, i in scored[:top_k]]
    return out


def render_company_page_png(
    filename: str, content: bytes, page_no: int, bbox: Optional[list[float]] = None, zoom: float = 1.5
) -> bytes:
    """One page of an uploaded company file as PNG, with the evidence box drawn in red."""
    pdf_bytes = company_pdf_bytes(filename, content)
    if pdf_bytes is None:
        raise ValueError("该类型的企业资料没有页面可显示")
    with fitz.open(stream=pdf_bytes, filetype="pdf") as pdf:
        if not 1 <= page_no <= len(pdf):
            raise ValueError(f"页码超出范围：{page_no}")
        page = pdf[page_no - 1]
        if bbox:
            page.draw_rect(fitz.Rect(bbox) + (-3, -3, 3, 3), color=(0.85, 0.1, 0.1), width=2)
        return page.get_pixmap(matrix=fitz.Matrix(zoom, zoom)).tobytes("png")
