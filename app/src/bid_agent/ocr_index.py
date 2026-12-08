"""OCR cache indexer, provenance binder, and live PDF region cropper."""

from __future__ import annotations

import hashlib
import io
import json
import re
import unicodedata
from pathlib import Path
from typing import Optional

import fitz  # PyMuPDF
from bs4 import BeautifulSoup
from PIL import Image, ImageDraw

from .models import DocumentFragment, DocumentRecord, RequirementItem, SourceStatus

REPO_ROOT = Path(__file__).resolve().parents[3]
OCR_RESULTS_DIR = REPO_ROOT / "research" / "ocr" / "runs" / "both-tenders-f16-v1" / "results_json"
SOURCES_DIR = REPO_ROOT / "research" / "sources"
STANDARD_SAMPLES_PATH = REPO_ROOT / "research" / "data" / "standard_samples.v0.1.json"
RECOGNITION_OBS_PATH = REPO_ROOT / "research" / "ocr" / "recognition_observations.json"

_PRINTED_PAGE_PATTERNS = [
    re.compile(r"第\s*(\d{1,4})\s*页"),
    re.compile(r"^\s*[-—–]?\s*(\d{1,4})\s*[-—–]?\s*$"),
]

# Separate math-notation normalization from genuine OCR character-confusion warnings!
_MATH_REPLACEMENTS = [
    (re.compile(r"\$\s*\\geqslant\s*\$|\\geqslant"), "≥"),
    (re.compile(r"\$\s*\\leqslant\s*\$|\\leqslant"), "≤"),
    (re.compile(r"\$\s*\\geq\s*\$|\\geq|\\ge\b"), "≥"),
    (re.compile(r"\$\s*\\leq\s*\$|\\leq|\\le\b"), "≤"),
    (re.compile(r"\$\s*\\times\s*\$|\\times"), "×"),
    (re.compile(r"\$\s*\\pm\s*\$|\\pm"), "±"),
    (re.compile(r"\$([^$]{1,32})\$"), r"\1"),
]

# Suspicious OCR l/1 or unit errors (never silently overwritten; flagged for human verification!)
_OCR_SUSPICION_PATTERNS = [
    (re.compile(r"\d+1m/[wW]"), "疑似单位字符识别错误：小写 l 可能误识为数字 1（如 lm/w -> 1m/w），请核对原件"),
    (re.compile(r"\d+[lI]0{2,}"), "疑似数字 1 与字母 l/I 混淆，请核对原件"),
]


def _html_table_to_text(html: str) -> str:
    if "<table" not in html:
        return html
    soup = BeautifulSoup(html, "html.parser")
    rows: list[str] = []
    for tr in soup.find_all("tr"):
        cells = [c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"], recursive=False)]
        rows.append(" | ".join(cells))
    return "\n".join(rows) if rows else soup.get_text(" ", strip=True)


_OTSL_CELL_RE = re.compile(r"<(?:fcel|ecel|lcel|ucel|xcel|ched|rhed|srow)>")


def _otsl_table_to_text(raw: str) -> str:
    """MiniCPM-OCR "Table Recognition:" emits OTSL (<fcel> cell, <ecel> empty, <nl> row end).

    Rows are separated by a blank line; short single-line cells before a long cell (row number,
    item name) share one line, so a multi-line cell of numbered clauses keeps one clause per line.
    """
    if "<otsl>" not in raw:
        return raw
    body = re.sub(r"</?otsl>|<loc_\d+>", "", raw)
    rows: list[str] = []
    for row in body.split("<nl>"):
        cells = [c.strip() for c in _OTSL_CELL_RE.split(row) if c.strip()]
        lines: list[str] = []
        short: list[str] = []
        for cell in cells:
            if "\n" not in cell and len(cell) <= 24:
                short.append(cell)
                continue
            if short:
                lines.append(" | ".join(short))
                short = []
            lines.append(cell)
        if short:
            lines.append(" | ".join(short))
        if lines:
            rows.append("\n".join(lines))
    return "\n\n".join(rows)


OCR_SUSPICION_MESSAGES = frozenset(msg for _, msg in _OCR_SUSPICION_PATTERNS)


def find_ocr_suspicion(text: str) -> Optional[tuple[int, int, str]]:
    """First suspicious span (start, end, message) in OCR text, or None."""
    hits = [(m.start(), m.end(), msg) for pat, msg in _OCR_SUSPICION_PATTERNS for m in [pat.search(text)] if m]
    return min(hits) if hits else None


def normalize_ocr_text(raw_text: str) -> tuple[str, list[str], list[str]]:
    """Return (normalized_text, normalization_notes, ocr_warnings).

    Math notation equivalence is recorded separately from suspected OCR character errors
    and raw_text is NEVER mutated.
    """
    notes: list[str] = []
    warnings: list[str] = []
    plain = _html_table_to_text(raw_text)
    if "<table" in raw_text:
        notes.append("HTML表格已提取为管道分隔文本（保留原始HTML在raw_text）")
    if "<otsl>" in plain:
        plain = _otsl_table_to_text(plain)
        notes.append("OTSL表格已按行列提取为文本（保留原始OTSL在raw_text）")

    norm = unicodedata.normalize("NFKC", plain)
    if norm != plain:
        notes.append("执行了NFKC全半角规范化")

    for pattern, repl in _MATH_REPLACEMENTS:
        new_norm = pattern.sub(repl, norm)
        if new_norm != norm:
            notes.append(f"数学符号等价规范化（-> {repl}）")
            norm = new_norm

    for pattern, msg in _OCR_SUSPICION_PATTERNS:
        if pattern.search(norm):
            warnings.append(msg)

    return norm, notes, warnings


def _parse_printed_page(crop_blocks: list[dict]) -> Optional[int]:
    for block in reversed(crop_blocks):
        if block.get("label") == "number":
            txt = (block.get("content") or "").strip()
            for pat in _PRINTED_PAGE_PATTERNS:
                m = pat.search(txt)
                if m:
                    return int(m.group(1))
    return None


def _compact(text: str) -> str:
    norm = unicodedata.normalize("NFKC", text)
    for pattern, repl in _MATH_REPLACEMENTS:
        norm = pattern.sub(repl, norm)
    return re.sub(r"[\s，。；：、（）()【】\[\]“”\"'‘’《》<>|·\-—–]+", "", norm).lower()


def load_known_ocr_observations() -> dict[str, dict]:
    if not RECOGNITION_OBS_PATH.exists():
        return {}
    data = json.loads(RECOGNITION_OBS_PATH.read_text(encoding="utf-8"))
    by_req: dict[str, dict] = {}
    for obs in data.get("observations", []):
        req_id = obs.get("requirement_id")
        if req_id:
            by_req[req_id] = obs
    return by_req


def load_ocr_fragments_for_pages(
    source_id: str,
    pdf_pages: list[int],
    doc_id: str,
) -> tuple[dict[str, DocumentFragment], dict[int, Optional[int]]]:
    """Load real MiniCPM-OCR 1.0 results_json for requested pages and mint stable fragment IDs."""
    fragments: dict[str, DocumentFragment] = {}
    printed_by_pdf: dict[int, Optional[int]] = {}

    for page_no in sorted(set(pdf_pages)):
        page_path = OCR_RESULTS_DIR / f"{source_id}_page_{page_no:03d}.json"
        if not page_path.exists():
            printed_by_pdf[page_no] = None
            continue
        page_data = json.loads(page_path.read_text(encoding="utf-8"))
        blocks = page_data.get("crop_blocks", [])
        printed_page = _parse_printed_page(blocks)
        printed_by_pdf[page_no] = printed_page
        img_w = int(page_data.get("image_width") or 0)
        img_h = int(page_data.get("image_height") or 0)

        for idx, block in enumerate(blocks):
            order = int(block.get("order", idx))
            region_id = f"r{order:03d}"
            frag_id = f"{source_id}:p{page_no:03d}:{region_id}"
            raw_text = str(block.get("content") or "")
            norm_text, notes, warnings = normalize_ocr_text(raw_text)
            fragments[frag_id] = DocumentFragment(
                fragment_id=frag_id,
                doc_id=doc_id,
                source_id=source_id,
                pdf_page=page_no,
                printed_page=printed_page,
                region_id=region_id,
                label=str(block.get("label") or "text"),
                bbox=[float(v) for v in (block.get("bbox") or [])],
                image_width=img_w,
                image_height=img_h,
                raw_text=raw_text,
                normalized_text=norm_text,
                normalization_notes=notes,
                ocr_warnings=warnings,
            )

    return fragments, printed_by_pdf


def _infer_requirement_metadata(raw_req: dict) -> dict:
    """Attach structured deterministic check specs for known high-stakes clauses."""
    req_id = raw_req["id"]
    text = str(raw_req.get("requirement") or "")
    is_triangle = "▲" in text or "▲" in str(raw_req.get("title") or "")
    is_mandatory = "★" in text or "无效投标" in text or "否决" in text

    actor_role = "bidder"
    required_materials: list[str] = []
    numeric_spec: Optional[dict] = None

    if req_id == "HN-R050":
        numeric_spec = {
            "metric": "warranty_months",
            "op": ">=",
            "value": 36,
            "unit": "months",
            "label": "基础免费维护期≥36个月",
            "extra_required": {"response_hours_max": 1, "onsite_hours_max": 4},
        }
    elif req_id == "HN-R042":
        numeric_spec = {
            "metric": "extended_warranty_years",
            "op": ">=",
            "value": 6,
            "unit": "years",
            "tiers": {"4": 1, "5": 2, "6": 3},
            "label": "延长免费质保评分（4/5/6年分别得1/2/3分，不可与36个月基础维护混淆）",
            "requires_company_auth": True,
        }
        required_materials = ["enterprise_warranty_authorization"]
    elif req_id == "HN-R040":
        required_materials = ["contract", "acceptance", "first_invoice", "invoice_lookup"]
    elif req_id == "HN-R039":
        actor_role = "bidder_exact"
        numeric_spec = {
            "metric": "copyright_items",
            "op": ">=",
            "value": 6,
            "unit": "items",
            "label": "软件著作权6项（权利人必须为投标人本体，不可用关联公司替代）",
        }
    elif req_id == "HN-T024":
        numeric_spec = {
            "metric": "forecast_months",
            "op": ">=",
            "value": 12,
            "unit": "months",
            "label": "12个月历史趋势分析与未来12期预测",
        }
    elif req_id == "SX-T177":
        numeric_spec = {
            "metric": "luminous_efficacy",
            "op": ">=",
            "value": 12,
            "unit": "lm/w",
            "label": "光效≥12lm/w（OCR原文本含≥121m/w疑似误识警示）",
        }

    return {
        "is_triangle": is_triangle,
        "is_mandatory": is_mandatory,
        "actor_role": actor_role,
        "required_materials": required_materials,
        "numeric_spec": numeric_spec,
    }


def bind_requirement_to_ocr_fragments(
    req: RequirementItem,
    anchor_texts: list[str],
    fragments: dict[str, DocumentFragment],
    known_obs: dict[str, dict],
) -> RequirementItem:
    """Bind a requirement strictly to verified OCR fragments on its declared pages.

    Never trusts unverified IDs or rewritten quotes; unresolvable citations stay
    `unverified_source` so they enter the human review queue.
    """
    matched_ids: list[str] = []
    notes: list[str] = []
    has_ocr_warning = False

    page_frags = [f for f in fragments.values() if f.pdf_page in req.pdf_pages]
    # Try matching anchors first, then leading substring of requirement text
    search_terms = [a for a in anchor_texts if a and len(a.strip()) >= 4]
    if not search_terms and req.raw_text:
        search_terms = [req.raw_text.strip()[:28]]

    for frag in page_frags:
        frag_compact = _compact(frag.normalized_text)
        if not frag_compact:
            continue
        for term in search_terms:
            term_compact = _compact(term)
            if not term_compact:
                continue
            # Direct containment or strong 12-char prefix/substring match
            probe = term_compact[: min(len(term_compact), 16)]
            if term_compact in frag_compact or (len(probe) >= 6 and probe in frag_compact):
                if frag.fragment_id not in matched_ids:
                    matched_ids.append(frag.fragment_id)
                if frag.ocr_warnings:
                    has_ocr_warning = True
                    notes.extend(frag.ocr_warnings)
                break

    # Fallback: fuzzy token overlap on declared pages (still strictly verifiable to an existing fragment)
    if not matched_ids and page_frags and req.raw_text:
        req_compact = _compact(req.raw_text)
        best_frag: Optional[DocumentFragment] = None
        best_score = 0.0
        req_chunks = [req_compact[i : i + 4] for i in range(0, min(len(req_compact), 60), 4) if len(req_compact[i : i + 4]) == 4]
        for frag in page_frags:
            if frag.label in {"number", "header", "footer"}:
                continue
            fc = _compact(frag.normalized_text)
            if not fc or not req_chunks:
                continue
            hits = sum(1 for c in req_chunks if c in fc)
            score = hits / len(req_chunks)
            if score > best_score:
                best_score = score
                best_frag = frag
        if best_frag and best_score >= 0.35:
            matched_ids.append(best_frag.fragment_id)
            notes.append(f"通过片段词元重叠绑定（重叠率 {best_score:.0%}）")
            if best_frag.ocr_warnings:
                has_ocr_warning = True
                notes.extend(best_frag.ocr_warnings)

    # Check known OCR observations (e.g., SX-T177 `≥12lm/w` -> `≥121m/w`)
    obs = known_obs.get(req.req_id)
    if obs:
        has_ocr_warning = True
        notes.append(
            f"OCR误差记录[{obs.get('id')}]: 原PDF“{obs.get('expected')}”，OCR识别为“{obs.get('ocr')}”（{obs.get('type')}），需人工核对原件"
        )

    req.fragment_ids = matched_ids
    req.printed_pages = [fragments[fid].printed_page for fid in matched_ids] if matched_ids else [None]

    if not matched_ids:
        req.source_status = SourceStatus.UNVERIFIED_SOURCE
        notes.append("未能在声明页的OCR区域中定位该条款短摘，已转入待确认来源队列")
    elif has_ocr_warning:
        req.source_status = SourceStatus.OCR_WARNING
    else:
        req.source_status = SourceStatus.BOUND

    req.source_binding_notes = list(dict.fromkeys(notes))
    return req


def verify_candidate_citation(
    claimed_fragment_id: str,
    claimed_quote: str,
    fragments: dict[str, DocumentFragment],
) -> tuple[SourceStatus, str]:
    """Programmatic verifier for LLM-returned fragment IDs and quotes (M1 acceptance)."""
    if claimed_fragment_id not in fragments:
        return SourceStatus.UNVERIFIED_SOURCE, f"未知区域ID：{claimed_fragment_id}，无法定位来源"
    frag = fragments[claimed_fragment_id]
    q = _compact(claimed_quote)
    f = _compact(frag.normalized_text)
    if not q or q not in f:
        return (
            SourceStatus.UNVERIFIED_SOURCE,
            f"模型短摘经改写，未在区域 {claimed_fragment_id}（PDF第{frag.pdf_page}页）原文中匹配",
        )
    if frag.ocr_warnings:
        return SourceStatus.OCR_WARNING, "; ".join(frag.ocr_warnings)
    return SourceStatus.BOUND, f"已验证定位至 {claimed_fragment_id}（PDF第{frag.pdf_page}页）"


def load_tender_requirements_from_frozen_sample(
    source_id: str,
    req_ids: Optional[list[str]] = None,
    include_all_technical: bool = False,
    extra_curated_ids: Optional[list[str]] = None,
) -> tuple[DocumentRecord, dict[str, DocumentFragment], dict[str, RequirementItem]]:
    """Load tender document, OCR fragments, and source-bound requirements."""
    pdf_path = SOURCES_DIR / f"{source_id}.pdf"
    pdf_sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest() if pdf_path.exists() else ""
    page_count = 0
    if pdf_path.exists():
        with fitz.open(pdf_path) as doc:
            page_count = len(doc)

    tender_doc = DocumentRecord(
        doc_id=f"doc-tender-{source_id}",
        role="tender",
        name=f"{source_id}.pdf",
        source_id=source_id,
        version=1,
        sha256=pdf_sha,
        is_synthetic=False,
        page_count=page_count,
        summary=f"公开标书原件（已复用 MiniCPM-OCR 1.0 F16 + PP-DocLayoutV3 全量解析结果）",
    )

    samples = json.loads(STANDARD_SAMPLES_PATH.read_text(encoding="utf-8"))
    selected_raw: list[dict] = []
    wanted_set = set(req_ids or [])
    extra_set = set(extra_curated_ids or [])

    for r in samples.get("requirements", []):
        if r.get("source_id") != source_id:
            continue
        rid = r["id"]
        if req_ids is not None:
            if rid in wanted_set:
                selected_raw.append(r)
        elif include_all_technical:
            if r.get("origin") == "technical_inventory" or rid in extra_set:
                selected_raw.append(r)

    # Preserve requested order when req_ids is explicitly specified
    if req_ids is not None:
        order_map = {rid: i for i, rid in enumerate(req_ids)}
        selected_raw.sort(key=lambda x: order_map.get(x["id"], 9999))

    needed_pages: set[int] = set()
    # Always include template page for reference!
    if source_id == "henan-software":
        needed_pages.add(51)
    elif source_id == "shaanxi-equipment":
        needed_pages.update({97, 98})

    for r in selected_raw:
        for ref in r.get("references", []):
            if ref.get("pdf_page"):
                needed_pages.add(int(ref["pdf_page"]))

    fragments, _ = load_ocr_fragments_for_pages(source_id, sorted(needed_pages), tender_doc.doc_id)
    known_obs = load_known_ocr_observations()

    requirements: dict[str, RequirementItem] = {}
    for idx, r in enumerate(selected_raw, start=1):
        refs = r.get("references", [])
        pdf_pages = sorted({int(ref["pdf_page"]) for ref in refs if ref.get("pdf_page")})
        anchors = [str(ref.get("anchor") or "") for ref in refs if ref.get("anchor")]
        meta = _infer_requirement_metadata(r)

        req = RequirementItem(
            req_id=r["id"],
            source_id=source_id,
            original_no=r["id"],
            title=str(r.get("title") or r["id"]),
            category=str(r.get("category") or "技术参数"),
            origin=str(r.get("origin") or "technical_inventory"),
            is_triangle=meta["is_triangle"],
            is_mandatory=meta["is_mandatory"],
            raw_text=str(r.get("requirement") or "").replace("\n", ""),
            condition=str(r.get("condition") or "始终适用"),
            actor_role=meta["actor_role"],
            required_materials=meta["required_materials"] or list(r.get("materials") or []),
            numeric_spec=meta["numeric_spec"],
            consequence=str(r.get("consequence") or ""),
            pdf_pages=pdf_pages,
        )
        req = bind_requirement_to_ocr_fragments(req, anchors, fragments, known_obs)
        requirements[req.req_id] = req

    return tender_doc, fragments, requirements


def render_fragment_crop_png(
    fragment: DocumentFragment,
    pad: int = 28,
    pdf_path_override: Optional[Path] = None,
    highlight_bbox: Optional[list[float]] = None,
) -> bytes:
    """Render the real tender PDF page region with a red bounding box highlight.

    With ``highlight_bbox`` (page points) the region is outlined thinly and the doubtful line gets
    the thick red box; the crop then centres on that line so it stays legible in a small preview.
    """
    pdf_path = pdf_path_override or (SOURCES_DIR / f"{fragment.source_id}.pdf")
    if not pdf_path.exists():
        raise FileNotFoundError(f"Tender PDF not found: {pdf_path.name}")

    with fitz.open(pdf_path) as doc:
        page_idx = fragment.pdf_page - 1
        if page_idx < 0 or page_idx >= len(doc):
            raise ValueError(f"Invalid PDF page {fragment.pdf_page}")
        page = doc[page_idx]
        # Render at 2x DPI for crisp Chinese text
        pix = page.get_pixmap(matrix=fitz.Matrix(2.0, 2.0), alpha=False)
        img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)

    if len(fragment.bbox) == 4 and fragment.image_width > 0 and fragment.image_height > 0:
        sx = img.width / float(fragment.image_width)
        sy = img.height / float(fragment.image_height)

        def to_px(box: list[float]) -> tuple[int, int, int, int]:
            return (
                max(0, int(box[0] * sx)),
                max(0, int(box[1] * sy)),
                min(img.width - 1, int(box[2] * sx)),
                min(img.height - 1, int(box[3] * sy)),
            )

        x1, y1, x2, y2 = to_px(fragment.bbox)
        line = to_px(highlight_bbox) if highlight_bbox and len(highlight_bbox) == 4 else None
        draw = ImageDraw.Draw(img, "RGBA")
        if line:
            draw.rectangle([x1, y1, x2, y2], outline=(220, 38, 38, 110), width=2)
            lx1, ly1, lx2, ly2 = line
            draw.rectangle([lx1, ly1, lx2, ly2], fill=(250, 204, 21, 60))
            for offset in range(4):
                draw.rectangle(
                    [max(0, lx1 - offset), max(0, ly1 - offset), min(img.width - 1, lx2 + offset), min(img.height - 1, ly2 + offset)],
                    outline=(220, 38, 38, 255),
                )
            ctx = max(pad * 4, (ly2 - ly1) * 2)
            img = img.crop((max(0, x1 - pad), max(0, ly1 - ctx), min(img.width, x2 + pad), min(img.height, ly2 + ctx)))
        else:
            for offset in range(3):
                draw.rectangle(
                    [max(0, x1 - offset), max(0, y1 - offset), min(img.width - 1, x2 + offset), min(img.height - 1, y2 + offset)],
                    outline=(220, 38, 38),
                )
            # Crop with generous vertical/horizontal context around the highlighted region
            cx1 = max(0, x1 - pad * 3)
            cy1 = max(0, y1 - pad * 3)
            cx2 = min(img.width, x2 + pad * 3)
            cy2 = min(img.height, y2 + pad * 3)
            img = img.crop((cx1, cy1, cx2, cy2))

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()
