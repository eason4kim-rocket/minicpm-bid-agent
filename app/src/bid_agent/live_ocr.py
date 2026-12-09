"""Live MiniCPM-OCR 1.0 recognition of scanned tender pages, with a re-read feedback loop.

The official SDK pipeline is: layout detection -> crop each region -> recognize each crop with a
region-type prompt. The app does not ship the PaddlePaddle layout model, so regions are cut by a
deterministic whitespace projection (blank rows separate blocks; ruled blocks are treated as
tables). Every crop is then recognized by the local MiniCPM-OCR service.

Feedback loop: each recognition result is checked (empty output, truncation, degenerate
repetition, suspicious l/1 unit confusion). A region with any issue is re-rendered from the PDF at
twice the resolution and recognized again. If the re-read is clean it is adopted and both readings
are recorded; if it is still problematic the fragment keeps OCR warnings, which routes every
requirement bound to it to the human confirmation gate. Nothing is silently corrected.
"""

from __future__ import annotations

import difflib
import io
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Protocol

import fitz
from PIL import Image

from .models import DocumentFragment
from .ocr_index import OCR_SUSPICION_MESSAGES, find_ocr_suspicion, normalize_ocr_text

# 144 dpi: the same page raster size the cached 181-page MiniCPM-OCR run used (A4 -> 1191x1684).
OCR_ZOOM = 2.0
REREAD_ZOOM = 4.0
_INK_THRESHOLD = 170  # gray value below which a pixel counts as ink
_MERGE_GAP_PX = 14  # blank rows shorter than this stay inside one block (line spacing)
_MAX_BLOCK_PX = 900  # taller blocks are split at their widest internal gap
_MIN_BLOCK_PX = 5
_PAD_PX = 8
_RULE_FRACTION = 0.55  # a row inked across >55% of the width is a table rule

_PROMPTS = {"text": "Text Recognition:", "table": "Table Recognition:"}
# "第 57页 共 113页", "第57页", "- 57 -", "57"
_PRINTED_PAGE_RE = re.compile(r"^\s*(?:第\s*(\d{1,4})\s*页(?:\s*共\s*\d{1,4}\s*页)?|[-—–]?\s*(\d{1,4})\s*[-—–]?)\s*$")
_REPEAT_RE = re.compile(r"(.{1,8}?)\1{9,}", re.S)
_LINE_DELIM_RE = re.compile(r"\n|<[a-z_0-9]+>")
_LINE_MATCH_RATIO = 0.6
_MAX_STRIP_TRIES = 4


class OcrGateway(Protocol):
    def ocr_recognize(self, image_png: bytes, prompt: str = ..., *, max_tokens: int = ...) -> tuple[Optional[str], str]: ...


@dataclass
class Region:
    x0: int
    y0: int
    x1: int
    y1: int
    label: str = "text"


@dataclass
class LiveOcrReport:
    pages: list[int] = field(default_factory=list)
    skipped_pages: list[int] = field(default_factory=list)
    regions: int = 0
    reread: int = 0
    resolved: int = 0
    escalated: int = 0
    failed: int = 0
    seconds: float = 0.0
    events: list[dict[str, Any]] = field(default_factory=list)

    def as_details(self) -> dict[str, Any]:
        return {
            "ocr_pages": self.pages,
            "skipped_pages": self.skipped_pages,
            "regions": self.regions,
            "reread": self.reread,
            "resolved_by_reread": self.resolved,
            "escalated_to_review": self.escalated,
            "failed": self.failed,
            "seconds": round(self.seconds, 1),
            "events": self.events[:40],
        }


def _profile(img: Image.Image, size: tuple[int, int]) -> list[int]:
    """Mean ink per row (size=(1,h)) or per column (size=(w,1)), 0..255."""
    return list(img.resize(size, Image.BOX).getdata())


def _runs(profile: list[int], threshold: int = 1) -> list[tuple[int, int]]:
    runs: list[tuple[int, int]] = []
    start: Optional[int] = None
    for i, v in enumerate(profile):
        if v >= threshold and start is None:
            start = i
        elif v < threshold and start is not None:
            runs.append((start, i))
            start = None
    if start is not None:
        runs.append((start, len(profile)))
    return runs


def segment_page(gray: Image.Image) -> list[Region]:
    """Cut a grayscale page raster into reading-order blocks by whitespace projection."""
    ink = gray.point(lambda v: 255 if v < _INK_THRESHOLD else 0)
    w, h = ink.size
    rows = _profile(ink, (1, h))

    bands: list[list[int]] = []
    for y0, y1 in _runs(rows):
        if bands and y0 - bands[-1][1] < _MERGE_GAP_PX:
            bands[-1][1] = y1
        else:
            bands.append([y0, y1])

    def split(y0: int, y1: int) -> list[tuple[int, int]]:
        if y1 - y0 <= _MAX_BLOCK_PX:
            return [(y0, y1)]
        gaps = [(b - a, a, b) for a, b in _runs([255 - v for v in rows[y0:y1]], threshold=255)]
        gaps = [g for g in gaps if 0 < g[1] and g[2] < y1 - y0]
        if not gaps:
            return [(y0, y1)]
        _, a, b = max(gaps)
        return split(y0, y0 + a) + split(y0 + b, y1)

    regions: list[Region] = []
    for y0, y1 in (part for band in bands for part in split(*band)):
        if y1 - y0 < _MIN_BLOCK_PX:
            continue
        cols = _profile(ink.crop((0, y0, w, y1)), (w, 1))
        col_runs = _runs(cols)
        if not col_runs:
            continue
        x0, x1 = col_runs[0][0], col_runs[-1][1]
        # Scanner border shadows: hairline full-width bands carry no text.
        if x1 - x0 > w * 0.98 and y1 - y0 < 8:
            continue
        ruled = sum(1 for v in rows[y0:y1] if v > 255 * _RULE_FRACTION) >= 2
        regions.append(
            Region(
                max(0, x0 - _PAD_PX),
                max(0, y0 - _PAD_PX),
                min(w, x1 + _PAD_PX),
                min(h, y1 + _PAD_PX),
                "table" if ruled and y1 - y0 > 40 else "text",
            )
        )
    return regions


def assess_recognition(text: Optional[str], finish: str) -> list[str]:
    """Issues that make a recognition result untrustworthy without a second look."""
    if text is None:
        return [f"MiniCPM-OCR 调用失败：{finish}"]
    issues: list[str] = []
    if not text.strip():
        issues.append("识别结果为空")
    if finish == "length":
        issues.append("识别输出被截断")
    if _REPEAT_RE.search(text):
        issues.append("疑似重复解码")
    issues.extend(normalize_ocr_text(text)[2])
    return issues


def _png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _render_gray(page: fitz.Page, zoom: float, clip: Optional[fitz.Rect] = None) -> Image.Image:
    pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), colorspace=fitz.csGRAY, clip=clip, alpha=False)
    return Image.frombytes("L", (pix.width, pix.height), pix.samples)


def _line_strips(gray: Image.Image) -> list[tuple[int, int]]:
    """Text-line bands of a region raster, ignoring vertical table rules and horizontal rules."""
    ink = gray.point(lambda v: 255 if v < _INK_THRESHOLD else 0)
    w, h = ink.size
    cols = _profile(ink, (w, 1))
    for x, v in enumerate(cols):
        if v > 255 * 0.6:  # vertical rule: blank it so it does not join every line
            ink.paste(0, (x, 0, x + 1, h))
    rows = [v if v < 255 * 0.5 else 0 for v in _profile(ink, (1, h))]
    bands: list[list[int]] = []
    for a, b in _runs(rows):
        if bands and a - bands[-1][1] < 6:
            bands[-1][1] = b
        else:
            bands.append([a, b])
    return [(a, b) for a, b in bands if b - a > 12]


def _line_bounds(text: str, start: int, end: int) -> tuple[int, int]:
    """Bounds of the OCR output line (between newlines / OTSL tags) that holds [start, end)."""
    line_start = 0
    for m in _LINE_DELIM_RE.finditer(text, 0, start):
        line_start = m.end()
    m = _LINE_DELIM_RE.search(text, end)
    return line_start, (m.start() if m else len(text))


def _map_span(a: str, b: str, start: int, end: int) -> tuple[int, int]:
    """Map a span of string a onto the aligned span of string b."""
    ops = difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()

    def pos(p: int, side: str) -> int:
        for tag, i1, i2, j1, j2 in ops:
            if i1 <= p < i2 or (side == "end" and i1 < p == i2):
                if tag == "equal":
                    return j1 + (p - i1)
                return j1 if side == "start" else j2
        return len(b)

    return pos(start, "start"), pos(end, "end")


def _context(text: str, start: int, end: int, pad: int = 18) -> str:
    return text[max(0, start - pad) : end + pad].replace("\n", " ")


def _reread_suspicious_line(
    page: fitz.Page, reg: Region, text: str, gateway: OcrGateway
) -> Optional[dict[str, Any]]:
    """Zoom into only the text line holding a suspicious span and recognize that line again.

    Returns None when the line cannot be located on the page (caller falls back to re-reading
    the whole region), otherwise the re-read line and the span it maps to.
    """
    hit = find_ocr_suspicion(text)
    if not hit:
        return None
    s, e, _ = hit
    ls, le = _line_bounds(text, s, e)
    line = text[ls:le].strip()
    ls += text[ls:le].find(line)
    clip = fitz.Rect(reg.x0, reg.y0, reg.x1, reg.y1) / OCR_ZOOM
    gray = _render_gray(page, REREAD_ZOOM, clip)
    strips = _line_strips(gray)
    if not strips or not line:
        return None
    lines = [x for x in _LINE_DELIM_RE.split(text) if x.strip()]
    before = [x for x in _LINE_DELIM_RE.split(text[:ls]) if x.strip()]
    est = round(len(before) / max(1, len(lines)) * len(strips))
    order = sorted(range(len(strips)), key=lambda i: abs(i - est))[:_MAX_STRIP_TRIES]
    pad = int(2 * REREAD_ZOOM)
    for i in order:
        a, b = strips[i]
        crop = gray.crop((0, max(0, a - pad), gray.width, min(gray.height, b + pad)))
        reread, finish = gateway.ocr_recognize(_png(crop), _PROMPTS["text"], max_tokens=512)
        if reread is None:
            return {"line": line, "reread": None, "finish": finish}
        reread = reread.strip()
        if difflib.SequenceMatcher(None, line, reread, autojunk=False).ratio() < _LINE_MATCH_RATIO:
            continue
        rs, re_ = _map_span(line, reread, s - ls, e - ls)
        # Strip rows are REREAD_ZOOM pixels of the region clip; convert back to page points.
        line_bbox = [
            round(clip.x0, 1),
            round(clip.y0 + max(0, a - pad) / REREAD_ZOOM, 1),
            round(clip.x1, 1),
            round(clip.y0 + min(gray.height, b + pad) / REREAD_ZOOM, 1),
        ]
        return {
            "line": line,
            "reread": reread,
            "finish": finish,
            "abs_span": (s, e),
            "replacement": reread[rs:re_],
            "strip": i,
            "line_bbox": line_bbox,
        }
    return None


def recognize_scanned_pages(
    pdf_path: "Path | bytes",
    pages: list[int],
    *,
    doc_id: str,
    source_id: str,
    gateway: OcrGateway,
    max_pages: int = 6,
) -> tuple[dict[str, DocumentFragment], LiveOcrReport]:
    """Run live MiniCPM-OCR over scanned pages and return bbox-bound fragments plus a loop report.

    pdf_path may also be the PDF's bytes (company documents are read from the upload payload).
    """
    report = LiveOcrReport(pages=list(pages[:max_pages]), skipped_pages=list(pages[max_pages:]))
    fragments: dict[str, DocumentFragment] = {}
    started = time.monotonic()

    consecutive_failures = 0
    opened = fitz.open(stream=pdf_path, filetype="pdf") if isinstance(pdf_path, (bytes, bytearray)) else fitz.open(pdf_path)
    with opened as pdf:
        for page_idx, page_no in enumerate(list(report.pages)):
            page = pdf[page_no - 1]
            gray = _render_gray(page, OCR_ZOOM)
            regions = segment_page(gray)
            page_frags: list[DocumentFragment] = []
            aborted = False
            for order, reg in enumerate(regions):
                if consecutive_failures >= 2:
                    aborted = True
                    break
                report.regions += 1
                prompt = _PROMPTS[reg.label]
                text, finish = gateway.ocr_recognize(_png(gray.crop((reg.x0, reg.y0, reg.x1, reg.y1))), prompt)
                consecutive_failures = consecutive_failures + 1 if text is None else 0
                issues = assess_recognition(text, finish)
                notes: list[str] = []
                warnings: list[str] = []
                warning_lines: list[str] = []
                warning_line_bboxes: list[list[float]] = []
                frag_id = f"{source_id}:p{page_no:03d}:r{order:03d}"

                if issues and text is not None:
                    report.reread += 1
                    first = text
                    line_fix = _reread_suspicious_line(page, reg, text, gateway) if find_ocr_suspicion(text) else None
                    whole_region = not (line_fix and line_fix["reread"] is not None)
                    if not whole_region:
                        # Localized check: splice only the aligned span from the zoomed line read.
                        s0, e0 = line_fix["abs_span"]
                        candidate = text[:s0] + line_fix["replacement"] + text[e0:]
                        line_issues = assess_recognition(line_fix["reread"], line_fix["finish"])
                        issues2 = line_issues or assess_recognition(candidate, finish)
                        method = f"定位到可疑行并以 {int(REREAD_ZOOM * 72)}dpi 单行放大重识别"
                        evidence = f"首读「{_context(first, s0, e0)}」；单行复读「{line_fix['reread'][:80]}」"
                    else:
                        clip = fitz.Rect(reg.x0, reg.y0, reg.x1, reg.y1) / OCR_ZOOM
                        text2, finish2 = gateway.ocr_recognize(
                            _png(_render_gray(page, REREAD_ZOOM, clip)), prompt, max_tokens=4096
                        )
                        candidate = text2
                        issues2 = assess_recognition(text2, finish2)
                        method = f"以 {int(REREAD_ZOOM * 72)}dpi 整区放大重识别"
                        hit = find_ocr_suspicion(first)
                        evidence = (
                            f"首读「{_context(first, hit[0], hit[1]) if hit else first[:60]}」；"
                            f"复读「{(text2 or '')[:60]}」"
                        )
                    if not issues2:
                        report.resolved += 1
                        notes.append(f"首次识别存在问题（{'；'.join(issues)}），Agent {method}后问题消除，采用复读结果。{evidence}")
                        report.events.append(
                            {"fragment_id": frag_id, "action": "reread_resolved", "issues": issues, "evidence": evidence}
                        )
                        text = candidate
                    else:
                        report.escalated += 1
                        if not whole_region and all(i in OCR_SUSPICION_MESSAGES for i in [*issues, *issues2]):
                            # Only the located line is doubtful; the rest of the region read cleanly.
                            warning_lines.append(normalize_ocr_text(line_fix["line"])[0])
                            warning_line_bboxes.append(line_fix["line_bbox"])
                        warnings.extend(issues2)
                        warnings.append(f"Agent {method}后仍存在问题，已转人工核对原件。{evidence}")
                        report.events.append(
                            {
                                "fragment_id": frag_id,
                                "action": "escalated",
                                "issues": issues2,
                                "evidence": evidence,
                                "line_bbox": line_fix["line_bbox"] if not whole_region else None,
                            }
                        )
                        if candidate and whole_region:
                            text = candidate
                elif issues:
                    report.failed += 1
                    warnings.extend(issues)
                    report.events.append({"fragment_id": frag_id, "action": "failed", "issues": issues})

                raw = text or ""
                norm, norm_notes, _ = normalize_ocr_text(raw)
                label = reg.label
                if (
                    reg.y0 > gray.height * 0.86
                    and len(norm.strip()) <= 24
                    and _PRINTED_PAGE_RE.match(norm.strip() or "x")
                ):
                    label = "number"
                page_frags.append(
                    DocumentFragment(
                        fragment_id=frag_id,
                        doc_id=doc_id,
                        source_id=source_id,
                        pdf_page=page_no,
                        region_id=f"r{order:03d}",
                        label=label,
                        bbox=[reg.x0 / OCR_ZOOM, reg.y0 / OCR_ZOOM, reg.x1 / OCR_ZOOM, reg.y1 / OCR_ZOOM],
                        image_width=int(round(page.rect.width)),
                        image_height=int(round(page.rect.height)),
                        raw_text=raw,
                        normalized_text=norm,
                        normalization_notes=[*notes, *norm_notes, "MiniCPM-OCR 1.0 实时识别"],
                        ocr_warnings=warnings,
                        ocr_warning_lines=warning_lines,
                        ocr_warning_line_bboxes=warning_line_bboxes,
                    )
                )

            if aborted:
                # The service went away mid-run: keep this and later pages as pending-OCR placeholders
                # rather than returning a partially recognized page as if it were complete.
                report.skipped_pages = report.pages[page_idx:] + report.skipped_pages
                report.pages = report.pages[:page_idx]
                break

            printed: Optional[int] = None
            for frag in page_frags:
                if frag.label == "number":
                    m = _PRINTED_PAGE_RE.match(frag.normalized_text.strip())
                    if m:
                        printed = int(m.group(1) or m.group(2))
            for frag in page_frags:
                frag.printed_page = printed
                fragments[frag.fragment_id] = frag

    report.seconds = time.monotonic() - started
    return fragments, report
