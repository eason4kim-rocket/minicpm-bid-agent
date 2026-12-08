"""Arbitrary user-uploaded tender PDF & company DOCX/PDF/TXT ingestion pipeline."""

from __future__ import annotations

import hashlib
import io
import json
import re
from pathlib import Path
from typing import Optional
from uuid import uuid4

import fitz  # PyMuPDF
from docx import Document as DocxDocument

from .model_gateway import LocalMiniCPMGateway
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
    r"^(?:[（(]?\d{1,3}[)）\.、]|[一二三四五六七八九十]+[、\.])\s*[▲★\*]?"
)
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


def extract_text_from_document_bytes(filename: str, content: bytes) -> str:
    """Extract clean plain text from .pdf, .docx, .txt, .md, or .json files."""
    ext = Path(filename).suffix.lower()
    if ext == ".docx":
        doc = DocxDocument(io.BytesIO(content))
        parts: list[str] = []
        for p in doc.paragraphs:
            t = p.text.strip()
            if t:
                parts.append(t)
        for tbl in doc.tables:
            for row in tbl.rows:
                cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                line = " | ".join(c for c in cells if c)
                if line:
                    parts.append(line)
        return "\n".join(parts)

    if ext == ".pdf":
        parts = []
        with fitz.open(stream=content, filetype="pdf") as pdf:
            for idx, page in enumerate(pdf, start=1):
                txt = (page.get_text("text") or "").strip()
                if txt:
                    parts.append(f"【第{idx}页】\n{txt}")
        return "\n\n".join(parts)

    return content.decode("utf-8", errors="ignore")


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

            for order, b in enumerate(sorted(text_blocks, key=lambda x: (round(x[1] / 10), x[0]))):
                raw_text = str(b[4]).strip()
                if not raw_text:
                    continue
                norm_text, notes, warnings = normalize_ocr_text(raw_text)
                region_id = f"r{order:03d}"
                frag_id = f"{source_id}:p{page_no:03d}:{region_id}"
                label = "number" if (b[1] > img_h * 0.86 and len(raw_text) <= 18) else "text"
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
    # Extract title before first colon if present (e.g. "1）门诊费用统计：...")
    m = re.match(r"^(?:[（(]?\d{1,3}[)）\.、]\s*)?[▲★\*]?\s*([^：:。；;]{2,26})[：:]", line)
    if m:
        return m.group(1).strip()
    stripped = re.sub(r"^[（(]?\d{1,3}[)）\.、]\s*[▲★\*]?\s*", "", line)
    return stripped[:20] + ("…" if len(stripped) > 20 else "") or f"技术条款 {seq}"


def extract_requirements_from_uploaded_fragments(
    fragments: dict[str, DocumentFragment],
    source_id: str,
    *,
    max_items: int = 50,
    processing_warnings: Optional[list[str]] = None,
) -> dict[str, RequirementItem]:
    """Deterministically extract requirement items directly bound to verified PDF fragments."""
    warnings = processing_warnings if processing_warnings is not None else []
    reqs: dict[str, RequirementItem] = {}
    seq = 0

    for frag in fragments.values():
        if frag.label in {"number", "header", "footer"}:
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
        if len(text) < 16:
            continue

        chunks: list[str] = []
        buf: list[str] = []
        for ln in (raw_ln.strip() for raw_ln in text.splitlines()):
            if not ln:
                # A blank line separates table rows / paragraphs: never glue across it.
                if buf:
                    chunks.append("".join(buf))
                    buf = []
                continue
            if _NUMBERED_CLAUSE_RE.match(ln) and buf:
                chunks.append("".join(buf))
                buf = [ln]
            else:
                buf.append(ln)
        if buf:
            chunks.append("".join(buf))

        for chunk in chunks:
            looks_numbered = bool(_NUMBERED_CLAUSE_RE.match(chunk))
            # Short numbered parameter lines ("2、★亮度:≥3400 流明;") are real requirements.
            short_spec = looks_numbered and len(chunk) >= 8 and bool(re.search(r"[★▲≥≤<>＞＜]", chunk))
            if len(chunk) < 18 and not short_spec:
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
            is_tri = "▲" in chunk
            is_mand = "★" in chunk or "无效投标" in chunk or "否决" in chunk

            numeric_spec = None
            m_months = re.search(r"(?:免费维护|质保)[^\d]{0,10}(\d{1,3})\s*个月", chunk)
            if m_months:
                numeric_spec = {
                    "metric": "warranty_months",
                    "op": ">=",
                    "value": int(m_months.group(1)),
                    "unit": "months",
                    "label": f"免费维护/质保≥{m_months.group(1)}个月",
                }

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
                fragment_ids=[frag.fragment_id],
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
                    fragment_ids=[frag.fragment_id],
                    pdf_pages=[frag.pdf_page],
                    printed_pages=[frag.printed_page],
                    source_status=SourceStatus.BOUND,
                    source_binding_notes=[f"从上传PDF第{frag.pdf_page}页原文块提取"],
                )

    return reqs


def _char_bigrams(text: str) -> set[str]:
    cleaned = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]+", "", text or "").lower()
    if len(cleaned) < 2:
        return set()
    return {cleaned[i : i + 2] for i in range(len(cleaned) - 1)}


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
) -> tuple[list[CompanyFact], str]:
    """Parse an uploaded company file (.json / .docx / .pdf / .txt / .md) into CompanyFacts."""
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
                            }
                        )
                    )
                if facts:
                    return facts, "structured_json_ingest"
        except Exception:
            pass

    # 2. Extract plain text from DOCX / PDF / TXT / MD
    raw_text = extract_text_from_document_bytes(filename, content)
    if not raw_text.strip():
        return [], "empty_document"

    req_ids = list(requirements.keys())

    # 3. Prefer local MiniCPM when online & requested
    if gateway and use_llm:
        facts, model_used = gateway.extract_facts_from_free_text(
            raw_text,
            doc_id=doc_id,
            doc_name=filename,
            req_ids_catalog=req_ids,
            default_bidder=default_bidder,
            default_model=default_model,
            processing_warnings=warnings,
        )
        if facts and model_used.startswith("minicpm_local"):
            return facts, model_used

    # 4. Deterministic paragraph matching (explicit req IDs OR strong Chinese bigram overlap)
    paragraphs = [p.strip() for p in re.split(r"\n{1,}", raw_text) if len(p.strip()) >= 12]
    facts: list[CompanyFact] = []
    matched_pairs: set[tuple[str, int]] = set()

    for p_idx, para in enumerate(paragraphs):
        explicit_hits = [rid for rid in req_ids if rid in para]
        targets = list(explicit_hits)

        if not targets:
            p_grams = _char_bigrams(para)
            if len(p_grams) >= 6:
                scored: list[tuple[float, str]] = []
                for rid, req in requirements.items():
                    r_grams = _char_bigrams(req.title + " " + req.raw_text[:80])
                    if not r_grams:
                        continue
                    overlap = len(p_grams & r_grams) / max(1, min(len(p_grams), len(r_grams)))
                    if overlap >= 0.34:
                        scored.append((overlap, rid))
                scored.sort(reverse=True)
                if scored:
                    targets = [scored[0][1]]

        if not targets:
            continue

        # Extract deterministic attributes from paragraph
        material_types: list[str] = []
        if "合同" in para:
            material_types.append("contract")
        if "验收" in para:
            material_types.append("acceptance")
        if "首款发票" in para or "发票" in para:
            material_types.append("first_invoice")
        if "查验" in para:
            material_types.append("invoice_lookup")

        metric_val = None
        metric_unit = None
        m_m = re.search(r"(\d{1,3})\s*个月", para)
        m_y = re.search(r"(\d{1,2})\s*年", para)
        if m_m:
            metric_val = float(m_m.group(1))
            metric_unit = "months"
        elif m_y:
            metric_val = float(m_y.group(1))
            metric_unit = "years"

        actor_role = "affiliate" if "关联公司" in para or "关联研究院" in para else "bidder"
        model_match = re.search(r"([A-Za-z]{2,8}-[A-Za-z0-9\.-]{2,16})", para)
        detected_model = model_match.group(1) if model_match else default_model

        for rid in targets:
            if (rid, p_idx) in matched_pairs:
                continue
            matched_pairs.add((rid, p_idx))
            facts.append(
                CompanyFact(
                    fact_id=f"FACT-UP-{doc_id}-{rid}-{p_idx:02d}",
                    doc_id=doc_id,
                    doc_name=filename,
                    doc_version=2,
                    actor_role=actor_role,
                    actor_name=default_bidder,
                    product_model=detected_model,
                    target_req_ids=[rid],
                    summary=para[:160],
                    actual_response_spec=para,
                    metric_value=metric_val,
                    metric_unit=metric_unit,
                    extra_metrics={"authorized_by_company": ("授权" in para or "承诺函" in para or "公章" in para)},
                    material_types=material_types,
                    evidence_page_hint=f"{filename} 第{p_idx + 1}段",
                    raw_excerpt=para[:260],
                    is_synthetic=False,
                )
            )

    return facts, f"deterministic_{ext.lstrip('.') or 'text'}_parser"
