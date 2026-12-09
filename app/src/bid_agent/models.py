from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, Field


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class RowStatus(str, Enum):
    SUPPORTED = "supported"
    MISSING_MATERIAL = "missing_material"
    MISMATCH = "mismatch"
    NEEDS_REVIEW = "needs_review"
    CONFIRMED = "confirmed"


class SourceStatus(str, Enum):
    BOUND = "bound"
    UNVERIFIED_SOURCE = "unverified_source"
    OCR_WARNING = "ocr_warning"


class AgentStage(str, Enum):
    INGEST_TENDER = "ingest_tender"
    BIND_SOURCES = "bind_sources"
    INGEST_COMPANY_DOCS = "ingest_company_docs"
    EXTRACT_AND_MATCH = "extract_and_match"
    VERIFY_RULES = "verify_rules"
    GAP_TRIAGE = "gap_triage"
    SUPPLEMENT_RECHECK = "supplement_recheck"
    HUMAN_CONFIRMATION = "human_confirmation"
    EXPORT_READY = "export_ready"


class DocumentRecord(BaseModel):
    doc_id: str
    role: str  # tender | company_doc | supplement
    name: str
    source_id: str = ""
    version: int = 1
    sha256: str = ""
    is_synthetic: bool = False
    page_count: int = 0
    # File name under the project's upload folder, for opening the original.
    stored_name: str = ""
    uploaded_at: str = Field(default_factory=utc_now)
    summary: str = ""


class DocumentFragment(BaseModel):
    fragment_id: str
    doc_id: str
    source_id: str
    pdf_page: int
    printed_page: Optional[int] = None
    region_id: str
    label: str = "text"
    bbox: list[float] = Field(default_factory=list)
    image_width: int = 0
    image_height: int = 0
    raw_text: str = ""
    normalized_text: str = ""
    normalization_notes: list[str] = Field(default_factory=list)
    ocr_warnings: list[str] = Field(default_factory=list)
    # When set, ocr_warnings concern only these lines of the region (localized suspicion);
    # empty means the warnings apply to the whole region.
    ocr_warning_lines: list[str] = Field(default_factory=list)
    # Page-point boxes [x0, y0, x1, y1] of those lines, parallel to ocr_warning_lines ([] if unknown).
    ocr_warning_line_bboxes: list[list[float]] = Field(default_factory=list)
    # [top, bottom] of the ruled table row holding this text (page points), from the PDF's drawn
    # horizontal rules; empty when the text is not inside a ruled table (or the page is a scan).
    row_band: list[float] = Field(default_factory=list)


class RequirementItem(BaseModel):
    req_id: str
    source_id: str
    original_no: str = ""
    title: str = ""
    category: str = "技术参数"
    origin: str = "technical_inventory"  # technical_inventory | curated
    is_triangle: bool = False
    is_mandatory: bool = False
    raw_text: str = ""
    condition: str = "始终适用"
    actor_role: str = "bidder"  # bidder | manufacturer | rights_holder | any
    required_materials: list[str] = Field(default_factory=list)
    numeric_spec: Optional[dict[str, Any]] = None
    consequence: str = ""
    fragment_ids: list[str] = Field(default_factory=list)
    pdf_pages: list[int] = Field(default_factory=list)
    printed_pages: list[Optional[int]] = Field(default_factory=list)
    source_status: SourceStatus = SourceStatus.UNVERIFIED_SOURCE
    source_binding_notes: list[str] = Field(default_factory=list)
    # Page-point box of the exact doubtful OCR line inside the bound fragment, for the evidence crop.
    ocr_highlight_bbox: list[float] = Field(default_factory=list)


class CompanyFact(BaseModel):
    fact_id: str
    doc_id: str
    doc_name: str
    doc_version: int = 1
    actor_role: str = "bidder"  # bidder | affiliate | manufacturer | unknown
    actor_name: str = ""
    product_name: str = ""
    product_model: str = ""
    # True when product_model was read from the source (the paragraph, a JSON field, the model's own
    # extraction) rather than filled in from the project's bid model as a default.
    model_explicit: bool = False
    target_req_ids: list[str] = Field(default_factory=list)
    capability_tags: list[str] = Field(default_factory=list)
    summary: str = ""
    actual_response_spec: str = ""
    metric_value: Optional[float] = None
    metric_unit: Optional[str] = None
    extra_metrics: dict[str, Any] = Field(default_factory=dict)
    scope: str = "通用"
    material_types: list[str] = Field(default_factory=list)
    evidence_page_hint: str = ""
    raw_excerpt: str = ""
    # Where the excerpt sits in the uploaded original: 1-based page (PDF/image) and box in PDF points.
    source_page: Optional[int] = None
    source_bbox: Optional[list[float]] = None
    source_kind: str = ""  # text | ocr ("" for facts not read from an uploaded file)
    ocr_warnings: list[str] = Field(default_factory=list)
    # Rank of this excerpt for its requirement (higher is closer); None when not retrieved.
    retrieval_score: Optional[float] = None
    is_synthetic: bool = True
    updated_at: str = Field(default_factory=utc_now)


class CheckIssue(BaseModel):
    code: str
    severity: str = "high"  # high | medium | info
    category: str = "needs_review"  # missing_material | mismatch | needs_review | copy_paste | ocr_warning | stale_confirmation
    message: str
    suggested_action: str = ""


class ResponseRow(BaseModel):
    row_id: str
    template_id: str = "HN-F02"
    seq_no: str
    req_id: str
    item_name: str
    product_model: str = ""
    tender_requirement: str
    is_triangle: bool = False
    is_mandatory: bool = False
    matched_fact_ids: list[str] = Field(default_factory=list)
    fact_versions: dict[str, int] = Field(default_factory=dict)
    model_draft: str = ""
    user_response: str = ""
    deviation: str = "待补充"
    deviation_note: str = ""
    evidence_note: str = ""
    status: RowStatus = RowStatus.MISSING_MATERIAL
    issues: list[CheckIssue] = Field(default_factory=list)
    copy_paste_similarity: float = 0.0
    user_edited: bool = False
    confirmed_by: Optional[str] = None
    confirmed_at: Optional[str] = None
    confirmed_evidence_hash: Optional[str] = None
    confirmed_response_hash: Optional[str] = None
    needs_recheck: bool = False
    recheck_reason: str = ""
    last_updated_by_model: str = "deterministic_rule_engine"
    # MiniCPM's quoted judgement of model and figure (judge.py); applied only while its key still matches.
    evidence_judgement: Optional[dict[str, Any]] = None
    # Which quotes the rules found in the source, and the figure they re-computed (for display).
    judgement_check: dict[str, Any] = Field(default_factory=dict)


class AgentStep(BaseModel):
    step_id: str
    stage: AgentStage
    action: str
    status: str = "completed"  # completed | waiting_user | failed | skipped
    model_used: str = "deterministic_rule_engine"
    target_row_ids: list[str] = Field(default_factory=list)
    summary: str
    details: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=utc_now)


class ExportRecord(BaseModel):
    export_id: str
    mode: str  # draft | confirmed
    template_id: str
    docx_name: str
    xlsx_name: str
    json_name: str
    checklist_name: str
    sha256_manifest: dict[str, str] = Field(default_factory=dict)
    preflight_warnings: list[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=utc_now)


class TemplateSpec(BaseModel):
    template_id: str
    source_id: str
    name: str
    pdf_pages: list[int]
    printed_pages: list[int]
    columns: list[str]
    notes: str = ""


class ProjectState(BaseModel):
    project_id: str
    name: str
    project_code: str = ""
    bidder_name: str = "【合成演示】星河医智科技有限公司"
    product_model: str = "XH-YB-V3.2"
    template_id: str = "HN-F02"
    tender_source_id: str = "henan-software"
    uploaded_tender_filename: Optional[str] = None
    scope_mode: str = "hn_core_demo"  # hn_core_demo | hn_full_85 | sx_regression | uploaded_custom
    current_stage: AgentStage = AgentStage.INGEST_TENDER
    model_profile: str = "auto"  # auto | minicpm5_15b | minicpm5_2b | rules_only
    docs: list[DocumentRecord] = Field(default_factory=list)
    fragments: dict[str, DocumentFragment] = Field(default_factory=dict)
    requirements: dict[str, RequirementItem] = Field(default_factory=dict)
    facts: dict[str, CompanyFact] = Field(default_factory=dict)
    rows: list[ResponseRow] = Field(default_factory=list)
    agent_steps: list[AgentStep] = Field(default_factory=list)
    exports: list[ExportRecord] = Field(default_factory=list)
    version: int = 1
    created_at: str = Field(default_factory=utc_now)
    updated_at: str = Field(default_factory=utc_now)
