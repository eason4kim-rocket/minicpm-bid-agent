"""Persistent Agent State Machine for tender response drafting, gap triage, and incremental recheck."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Optional
from uuid import uuid4

from .ingestion import (
    DEFAULT_UPLOAD_ROOT,
    extract_company_facts_from_uploaded_doc,
    extract_requirements_from_uploaded_fragments,
    find_triangle_rule,
    parse_uploaded_tender_pdf,
    save_uploaded_bytes,
)
from .live_ocr import recognize_scanned_pages
from .model_gateway import LocalMiniCPMGateway
from .models import (
    AgentStage,
    AgentStep,
    CompanyFact,
    DocumentRecord,
    ProjectState,
    RequirementItem,
    ResponseRow,
    RowStatus,
    SourceStatus,
    utc_now,
)
from .ocr_index import load_tender_requirements_from_frozen_sample
from .judge import judge_evidence, judgement_key, wants_judgement
from .rules import (
    BID_MODEL_MISSING,
    compute_copy_paste_similarity,
    compute_evidence_hash,
    compute_response_hash,
    draft_facts,
    evaluate_row,
    finalize_deviation_note,
    match_facts_for_requirement,
)
from .seed_data import (
    BUILTIN_SUPPLEMENTS,
    HN_CORE_DEMO_REQ_IDS,
    SX_REGRESSION_REQ_IDS,
    SYNTHETIC_BIDDER_NAME,
    SYNTHETIC_PRODUCT_MODEL,
    TEMPLATE_SPECS,
    build_initial_henan_corpus,
    build_initial_shaanxi_corpus,
)
from .storage import ProjectStore

def _pages_zh(pages: list[int]) -> str:
    return "、".join(str(p) for p in pages)


def _company_doc_summary(log: dict[str, Any], n_facts: int, engine: str) -> str:
    parts = ["用户上传企业资料"]
    if log.get("page_count"):
        parts.append(f"共 {log['page_count']} 页")
    if log.get("ocr_pages"):
        parts.append(f"第 {_pages_zh(log['ocr_pages'])} 页由 MiniCPM-OCR 1.0 识别")
    if log.get("unread_pages"):
        parts.append(f"第 {_pages_zh(log['unread_pages'])} 页未读取")
    parts.append(f"检索出 {n_facts} 条带出处的证据段落（{engine}）")
    return "，".join(parts)


class BidAgentOrchestrator:
    """Single persistent state machine coordinating OCR indexing, matching, rules, supplements, and export gate."""

    def __init__(
        self,
        store: Optional[ProjectStore] = None,
        gateway: Optional[LocalMiniCPMGateway] = None,
        upload_root: Optional[Path] = None,
    ) -> None:
        self.store = store or ProjectStore()
        self.gateway = gateway or LocalMiniCPMGateway()
        self.upload_root = upload_root or DEFAULT_UPLOAD_ROOT

    def _add_step(
        self,
        state: ProjectState,
        stage: AgentStage,
        action: str,
        summary: str,
        *,
        status: str = "completed",
        model_used: str = "deterministic_rule_engine",
        target_row_ids: Optional[list[str]] = None,
        details: Optional[dict[str, Any]] = None,
    ) -> AgentStep:
        step = AgentStep(
            step_id=f"step-{uuid4().hex[:8]}",
            stage=stage,
            action=action,
            status=status,
            model_used=model_used,
            target_row_ids=target_row_ids or [],
            summary=summary,
            details=details or {},
        )
        state.agent_steps.append(step)
        state.current_stage = stage
        return step

    def create_project(
        self,
        *,
        name: str = "",
        scope_mode: str = "hn_core_demo",
        project_code: str = "豫财招标采购-2025-示例",
        use_llm: bool = False,
    ) -> ProjectState:
        """Create a new project and execute the initial end-to-end Agent pipeline."""
        project_id = f"proj-{uuid4().hex[:8]}"

        if scope_mode == "sx_regression":
            template_id = "SX-F01"
            source_id = "shaanxi-equipment"
            project_name = name or "陕西教育信息化设备-8列偏离表回归项目"
            bidder = "【合成演示】智教互联设备有限公司"
            model = "ZJ-HB86-Pro"
            tender_doc, fragments, reqs = load_tender_requirements_from_frozen_sample(
                source_id=source_id, req_ids=SX_REGRESSION_REQ_IDS
            )
            comp_docs, comp_facts = build_initial_shaanxi_corpus()
        elif scope_mode == "hn_full_85":
            template_id = "HN-F02"
            source_id = "henan-software"
            project_name = name or "河南医保软件-89条完整技术偏差表项目"
            bidder = SYNTHETIC_BIDDER_NAME
            model = SYNTHETIC_PRODUCT_MODEL
            tender_doc, fragments, reqs = load_tender_requirements_from_frozen_sample(
                source_id=source_id,
                include_all_technical=True,
                extra_curated_ids=["HN-R050", "HN-R042", "HN-R040", "HN-R039"],
            )
            comp_docs, comp_facts = build_initial_henan_corpus(include_bulk_85=True)
        else:
            scope_mode = "hn_core_demo"
            template_id = "HN-F02"
            source_id = "henan-software"
            project_name = name or "河南医保软件-核心技术偏差表闭环演示"
            bidder = SYNTHETIC_BIDDER_NAME
            model = SYNTHETIC_PRODUCT_MODEL
            tender_doc, fragments, reqs = load_tender_requirements_from_frozen_sample(
                source_id=source_id, req_ids=HN_CORE_DEMO_REQ_IDS
            )
            comp_docs, comp_facts = build_initial_henan_corpus(include_bulk_85=False)

        state = ProjectState(
            project_id=project_id,
            name=project_name,
            project_code=project_code,
            bidder_name=bidder,
            product_model=model,
            template_id=template_id,
            tender_source_id=source_id,
            scope_mode=scope_mode,
            docs=[tender_doc, *comp_docs],
            fragments=fragments,
            requirements=reqs,
            facts={f.fact_id: f for f in comp_facts},
        )

        # Stage 1: Ingest Tender OCR
        self._add_step(
            state,
            AgentStage.INGEST_TENDER,
            "load_minicpm_ocr_cache",
            f"已载入公开标书 {tender_doc.name}（共 {tender_doc.page_count} 页），索引 {len(fragments)} 个 MiniCPM-OCR 1.0 版面区域。",
            model_used="MiniCPM-OCR-1.0-F16 + PP-DocLayoutV3 (cached)",
            details={"pdf_sha256": tender_doc.sha256[:16], "fragments": len(fragments)},
        )

        # Stage 2: Bind Sources
        bound_cnt = sum(1 for r in reqs.values() if r.source_status == SourceStatus.BOUND)
        ocr_warn_cnt = sum(1 for r in reqs.values() if r.source_status == SourceStatus.OCR_WARNING)
        unverified_cnt = sum(1 for r in reqs.values() if r.source_status == SourceStatus.UNVERIFIED_SOURCE)
        self._add_step(
            state,
            AgentStage.BIND_SOURCES,
            "bind_requirement_provenance",
            f"完成 {len(reqs)} 条要求出处校验：已精准绑定 {bound_cnt} 条，OCR疑似误识警示 {ocr_warn_cnt} 条，待核验来源 {unverified_cnt} 条。",
            details={"bound": bound_cnt, "ocr_warning": ocr_warn_cnt, "unverified": unverified_cnt},
        )

        # Stage 3: Ingest Company Docs
        self._add_step(
            state,
            AgentStage.INGEST_COMPANY_DOCS,
            "ingest_synthetic_company_docs",
            f"已导入 {len(comp_docs)} 份企业资料（明确标注合成演示），提取 {len(comp_facts)} 条带角色/型号/页码的结构化企业事实。",
            details={"docs": [d.name for d in comp_docs], "facts": len(comp_facts)},
        )

        # Stage 4 & 5: Extract/Match & Rule Verify
        rows: list[ResponseRow] = []
        used_models: set[str] = set()
        for seq, req in enumerate(reqs.values(), start=1):
            matched = match_facts_for_requirement(req, state.facts)
            row = ResponseRow(
                row_id=f"row-{seq:03d}-{req.req_id}",
                template_id=template_id,
                seq_no=str(seq),
                req_id=req.req_id,
                item_name=req.title,
                product_model=matched[-1].product_model if matched else state.product_model,
                tender_requirement=req.raw_text,
                is_triangle=req.is_triangle,
                is_mandatory=req.is_mandatory,
            )
            llm_draft, model_used = self.gateway.draft_grounded_response(req, draft_facts(state, req, matched), use_llm=use_llm)
            used_models.add(model_used)
            self._judge(state, row, req, matched, use_llm)
            row = evaluate_row(state, row, req, matched, llm_draft=llm_draft, llm_model_name=model_used)
            rows.append(row)

        state.rows = rows
        self._add_step(
            state,
            AgentStage.VERIFY_RULES,
            "match_and_verify_rows",
            f"已完成 {len(rows)} 行响应草稿匹配与确定性规则校验（型号/主体/年限/材料组合/防照抄）。",
            model_used=", ".join(sorted(used_models)),
            details=self.compute_summary_counts(state),
        )

        # Stage 6: Gap Triage
        triage = self.compute_gap_triage(state)
        self._add_step(
            state,
            AgentStage.GAP_TRIAGE,
            "triage_gaps_and_plan_next_step",
            triage["headline"],
            status="waiting_user" if triage["blocking_count"] > 0 else "completed",
            target_row_ids=triage["blocking_row_ids"],
            details=triage,
        )

        return self.store.save(state)

    def create_project_from_upload(
        self,
        *,
        tender_filename: str,
        tender_bytes: bytes,
        company_files: Optional[list[tuple[str, bytes]]] = None,
        name: str = "",
        project_code: str = "",
        bidder_name: str = "本企业（待填写）",
        product_model: str = "",
        template_id: str = "HN-F02",
        page_range: str = "",
        max_items: int = 800,
        llm_row_budget: int = 45,
        use_llm: bool = False,
        use_ocr: bool = True,
        max_ocr_pages: int = 6,
        max_company_ocr_pages: int = 12,
    ) -> ProjectState:
        """Create a real project from any user-uploaded tender PDF + optional company docs."""
        if not tender_filename.lower().endswith(".pdf"):
            raise ValueError("招标文件目前仅支持上传 .pdf 格式")
        if template_id not in TEMPLATE_SPECS:
            template_id = "HN-F02"

        project_id = f"proj-{uuid4().hex[:8]}"
        source_id = f"upload-{project_id}"
        pdf_path, _ = save_uploaded_bytes(
            project_id, tender_filename, tender_bytes, upload_root=self.upload_root
        )

        processing_warnings: list[str] = []
        tender_doc, fragments, scanned_pages = parse_uploaded_tender_pdf(
            pdf_path,
            doc_id=f"doc-tender-{project_id}",
            source_id=source_id,
            page_range=page_range,
        )
        ocr_report = None
        ocr_offline_reason = ""
        if scanned_pages:
            if not use_ocr:
                ocr_offline_reason = "本次上传未启用实时 OCR"
            elif not self.gateway.health_status()["ocr"]["online"]:
                ocr_offline_reason = f"未检测到本地 MiniCPM-OCR 服务（{self.gateway.config.ocr_base_url}）"
            else:
                ocr_frags, ocr_report = recognize_scanned_pages(
                    pdf_path,
                    scanned_pages,
                    doc_id=tender_doc.doc_id,
                    source_id=source_id,
                    gateway=self.gateway,
                    max_pages=max_ocr_pages,
                )
                done = set(ocr_report.pages)
                merged = {k: v for k, v in fragments.items() if v.pdf_page not in done}
                merged.update(ocr_frags)
                fragments = dict(sorted(merged.items(), key=lambda kv: (kv[1].pdf_page, kv[1].region_id)))
                if ocr_report.skipped_pages:
                    processing_warnings.append(
                        f"实时 OCR 本轮最多识别 {max_ocr_pages} 个扫描页，第 {ocr_report.skipped_pages} 页未识别，仍为待识别占位项。"
                    )
            pending = [p for p in scanned_pages if not ocr_report or p not in ocr_report.pages]
            if ocr_offline_reason:
                processing_warnings.append(
                    f"检测到 {len(scanned_pages)} 个扫描页，{ocr_offline_reason}，这些页面仅作为待识别占位项。"
                )
            if pending:
                tender_doc.summary += f"；{len(pending)} 页扫描页未识别"
            if ocr_report and ocr_report.pages:
                tender_doc.summary = tender_doc.summary.replace(
                    f"，其中 {len(scanned_pages)} 页为扫描页待 OCR", f"，其中 {len(scanned_pages)} 页为扫描页"
                )
                tender_doc.summary += (
                    f"；{len(ocr_report.pages)} 页扫描页已由 MiniCPM-OCR 1.0 实时识别为 {ocr_report.regions} 个区域"
                )
        triangle_rule = find_triangle_rule(fragments, pdf_path)
        reqs = extract_requirements_from_uploaded_fragments(
            fragments,
            source_id=source_id,
            max_items=max_items,
            processing_warnings=processing_warnings,
            triangle_rule=triangle_rule,
        )
        if not reqs:
            raise ValueError("未能从上传的 PDF 指定页码中识别到有效条款，请检查页码范围或确认是否为扫描件")

        comp_docs: list[DocumentRecord] = []
        comp_facts: dict[str, CompanyFact] = {}
        parse_engines: set[str] = set()
        comp_reading: list[dict[str, Any]] = []
        comp_ocr_budget = max_company_ocr_pages

        for idx, (c_name, c_bytes) in enumerate(company_files or [], start=1):
            if not c_bytes:
                continue
            c_path, c_sha = save_uploaded_bytes(
                project_id, f"company-{idx:02d}-{Path(c_name).name}", c_bytes, upload_root=self.upload_root
            )
            c_doc_id = f"doc-company-{idx:02d}-{uuid4().hex[:4]}"
            log: dict[str, Any] = {}
            extracted, engine_used = extract_company_facts_from_uploaded_doc(
                c_name,
                c_bytes,
                doc_id=c_doc_id,
                requirements=reqs,
                default_bidder=bidder_name,
                default_model=product_model,
                gateway=self.gateway,
                use_llm=use_llm,
                processing_warnings=processing_warnings,
                use_ocr=use_ocr,
                max_ocr_pages=max(0, comp_ocr_budget),  # shared across all company files of this upload
                reading_log=log,
            )
            comp_ocr_budget -= len(log.get("ocr_pages") or [])
            comp_reading.append({"doc": c_name, **log})
            parse_engines.add(engine_used)
            comp_docs.append(
                DocumentRecord(
                    doc_id=c_doc_id,
                    role="company_doc",
                    name=c_name,
                    version=1,
                    sha256=c_sha,
                    is_synthetic=False,
                    page_count=log.get("page_count") or 0,
                    stored_name=c_path.name,
                    summary=_company_doc_summary(log, len(extracted), engine_used),
                )
            )
            for f in extracted:
                comp_facts[f.fact_id] = f

        project_name = name.strip() or f"{Path(tender_filename).stem} - 响应表项目"
        state = ProjectState(
            project_id=project_id,
            name=project_name,
            project_code=project_code.strip(),
            bidder_name=bidder_name.strip() or "本企业（待填写）",
            product_model=product_model.strip(),
            template_id=template_id,
            tender_source_id=source_id,
            uploaded_tender_filename=pdf_path.name,
            scope_mode="uploaded_custom",
            docs=[tender_doc, *comp_docs],
            fragments=fragments,
            requirements=reqs,
            facts=comp_facts,
        )

        self._add_step(
            state,
            AgentStage.INGEST_TENDER,
            "parse_uploaded_tender_pdf",
            tender_doc.summary,
            model_used=(
                "PyMuPDF(bbox); scanned pages pending OCR (not run)"
                if scanned_pages and not (ocr_report and ocr_report.pages)
                else "PyMuPDF(bbox)"
            ),
            details={
                "pdf_sha256": tender_doc.sha256[:16],
                "fragments": len(fragments),
                "scanned_pages": scanned_pages,
            },
        )
        if triangle_rule:
            where = f"招标文件第{triangle_rule.page}页" + ("" if triangle_rule.chosen_pages else "（不在选定页码内）")
            if triangle_rule.substantive:
                summary = (
                    f"{where}规定▲条款为实质性要求（“{triangle_rule.sentence[:60]}”），"
                    "本项目▲条款与★条款一样不允许负偏离，负偏离将阻止导出确认版。"
                    + ("" if triangle_rule.chosen_pages else "多包招标请核对该规定是否适用于本包。")
                )
            else:
                summary = (
                    f"招标文件对▲条款的规定不一致：{where}称▲条款为实质性要求（“{triangle_rule.sentence[:40]}”），"
                    f"第{triangle_rule.scoring_page}页又规定▲负偏离扣分（“{triangle_rule.scoring_sentence[:40]}”）。"
                    "▲条款未自动升级为不允许负偏离，请人工核对，必要时向采购人澄清。"
                )
            self._add_step(
                state,
                AgentStage.INGEST_TENDER,
                "triangle_clauses_are_substantive" if triangle_rule.substantive else "triangle_rule_conflict",
                summary,
                status="completed" if triangle_rule.substantive and triangle_rule.chosen_pages else "waiting_user",
                details=triangle_rule._asdict(),
            )
        if ocr_report is not None:
            self._add_step(
                state,
                AgentStage.INGEST_TENDER,
                "minicpm_ocr_live_recognition",
                (
                    f"MiniCPM-OCR 1.0 实时识别 {len(ocr_report.pages)} 个扫描页、{ocr_report.regions} 个区域"
                    f"（{ocr_report.seconds:.0f}s）。识别结果自检发现 {ocr_report.reread} 处可疑，已放大重识别："
                    f"{ocr_report.resolved} 处复读后消除，{ocr_report.escalated} 处仍存疑并转人工核对原件"
                    + (f"，{ocr_report.failed} 处调用失败" if ocr_report.failed else "")
                    + "。"
                ),
                status="completed" if not (ocr_report.escalated or ocr_report.failed) else "waiting_user",
                model_used=f"{self.gateway.config.ocr_model_name} (MiniCPM-OCR-1.0, live llama.cpp)",
                details=ocr_report.as_details(),
            )

        self._add_step(
            state,
            AgentStage.BIND_SOURCES,
            "extract_and_bind_uploaded_requirements",
            f"已从上传招标文件中抽取并绑定 {len(reqs)} 条带原文坐标的要求。",
            details={"requirements": len(reqs), "scanned_pages": len(scanned_pages)},
        )

        if comp_docs:
            self._add_step(
                state,
                AgentStage.INGEST_COMPANY_DOCS,
                "ingest_uploaded_company_docs",
                f"已逐页读取 {len(comp_docs)} 份上传企业资料"
                + (
                    f"（其中 {sum(len(r.get('ocr_pages') or []) for r in comp_reading)} 页扫描页/图片由 MiniCPM-OCR 1.0 实时识别）"
                    if any(r.get("ocr_pages") for r in comp_reading)
                    else ""
                )
                + f"，按每条要求从全文检索出 {len(comp_facts)} 条带页码的证据段落。",
                model_used=", ".join(sorted(parse_engines)) or "deterministic_parser",
                details={"company_docs": comp_reading},
            )

        rows: list[ResponseRow] = []
        used_models: set[str] = set()
        # Extraction is never truncated for speed; only LLM drafting is budgeted, ★/▲ clauses first.
        llm_req_ids: set[str] = set()
        draft_budget_note = ""
        if use_llm:
            ranked = sorted(reqs.values(), key=lambda r: not (r.is_mandatory or r.is_triangle))
            llm_req_ids = {r.req_id for r in ranked[: max(0, llm_row_budget)]}
            if len(reqs) > len(llm_req_ids):
                draft_budget_note = (
                    f"本次共 {len(reqs)} 条要求，大模型只起草其中 {len(llm_req_ids)} 条（★/▲ 优先），"
                    "其余行使用规则引擎草稿，可在工作台逐行重新起草。"
                )
        for seq, req in enumerate(reqs.values(), start=1):
            matched = match_facts_for_requirement(req, state.facts)
            row = ResponseRow(
                row_id=f"row-{seq:03d}-{req.req_id}",
                template_id=template_id,
                seq_no=str(seq),
                req_id=req.req_id,
                item_name=req.title,
                product_model=matched[-1].product_model if matched else state.product_model,
                tender_requirement=req.raw_text,
                is_triangle=req.is_triangle,
                is_mandatory=req.is_mandatory,
            )
            llm_draft, model_used = self.gateway.draft_grounded_response(
                req, draft_facts(state, req, matched), use_llm=req.req_id in llm_req_ids
            )
            used_models.add(model_used)
            self._judge(state, row, req, matched, req.req_id in llm_req_ids)
            row = evaluate_row(state, row, req, matched, llm_draft=llm_draft, llm_model_name=model_used)
            rows.append(row)

        state.rows = rows
        self._add_step(
            state,
            AgentStage.VERIFY_RULES,
            "match_and_verify_rows",
            f"已完成 {len(rows)} 行响应草稿匹配与规则校验。",
            model_used=", ".join(sorted(used_models)),
            details=self.compute_summary_counts(state),
        )
        if draft_budget_note:
            self._add_step(
                state,
                AgentStage.VERIFY_RULES,
                "llm_draft_budget",
                draft_budget_note,
                details={"llm_drafted": len(llm_req_ids), "requirements": len(reqs)},
            )

        triage = self.compute_gap_triage(state)
        self._add_step(
            state,
            AgentStage.GAP_TRIAGE,
            "triage_gaps_and_plan_next_step",
            triage["headline"],
            status="waiting_user" if triage["blocking_count"] > 0 else "completed",
            target_row_ids=triage["blocking_row_ids"],
            details=triage,
        )
        if processing_warnings:
            self._add_step(
                state,
                AgentStage.GAP_TRIAGE,
                "partial_extraction_warning",
                "解析范围存在明确限制：" + "；".join(processing_warnings),
                status="waiting_user",
                details={"warnings": processing_warnings, "is_complete": False},
            )
        return self.store.save(state)

    def compute_summary_counts(self, state: ProjectState) -> dict[str, int]:
        counts = {s.value: 0 for s in RowStatus}
        for row in state.rows:
            counts[row.status.value] = counts.get(row.status.value, 0) + 1
        counts["total"] = len(state.rows)
        counts["triangle_total"] = sum(1 for r in state.rows if r.is_triangle)
        counts["needs_recheck"] = sum(1 for r in state.rows if r.needs_recheck)
        counts["copy_paste_risks"] = sum(
            1 for r in state.rows if any(i.category == "copy_paste" for i in r.issues)
        )
        return counts

    def compute_gap_triage(self, state: ProjectState) -> dict[str, Any]:
        missing_rows = [r for r in state.rows if r.status == RowStatus.MISSING_MATERIAL]
        mismatch_rows = [r for r in state.rows if r.status == RowStatus.MISMATCH]
        review_rows = [r for r in state.rows if r.status == RowStatus.NEEDS_REVIEW]
        supported_unconfirmed = [r for r in state.rows if r.status == RowStatus.SUPPORTED]
        confirmed = [r for r in state.rows if r.status == RowStatus.CONFIRMED]

        next_actions: list[dict[str, Any]] = []
        if missing_rows:
            next_actions.append(
                {
                    "priority": 1,
                    "type": "request_supplement",
                    "title": f"补齐 {len(missing_rows)} 项缺失企业资料",
                    "rows": [r.req_id for r in missing_rows],
                    "detail": "；".join(f"{r.req_id}({r.issues[0].message[:42]})" for r in missing_rows[:4] if r.issues),
                }
            )
        if mismatch_rows:
            next_actions.append(
                {
                    "priority": 1,
                    "type": "resolve_mismatch",
                    "title": f"处理 {len(mismatch_rows)} 项型号/主体/参数不符",
                    "rows": [r.req_id for r in mismatch_rows],
                    "detail": "；".join(f"{r.req_id}({r.issues[0].message[:42]})" for r in mismatch_rows[:4] if r.issues),
                }
            )
        if review_rows:
            next_actions.append(
                {
                    "priority": 2,
                    "type": "human_review",
                    "title": f"人工复核 {len(review_rows)} 项待确认/变更失效/OCR警示条目",
                    "rows": [r.req_id for r in review_rows],
                    "detail": "；".join(f"{r.req_id}({r.issues[0].message[:42]})" for r in review_rows[:4] if r.issues),
                }
            )
        if supported_unconfirmed:
            next_actions.append(
                {
                    "priority": 3,
                    "type": "confirm_supported",
                    "title": f"人工确认 {len(supported_unconfirmed)} 项已有依据的响应草稿",
                    "rows": [r.req_id for r in supported_unconfirmed],
                    "detail": "已有企业事实支撑且无规则冲突，请审阅后点击“确认”锁定版本。",
                }
            )

        # Same scope as the export preflight: every row, confirmed or not, so the warning shows up as soon
        # as a ★ clause is set to 负偏离 rather than only after it has been confirmed.
        mandatory_negative = [r for r in state.rows if r.is_mandatory and r.deviation in {"负偏差", "负偏离"}]
        if mandatory_negative:
            next_actions.append(
                {
                    "priority": 1,
                    "type": "mandatory_negative_deviation",
                    "title": f"{len(mandatory_negative)} 项★/实质性条款为负偏离，投标将被判无效",
                    "rows": [r.req_id for r in mandatory_negative],
                    "detail": "★/实质性条款不允许负偏离；请补齐满足该条款的产品与证明，或放弃本次投标。",
                }
            )

        blocking_rows = list({r.row_id: r for r in missing_rows + mismatch_rows + review_rows + mandatory_negative}.values())
        can_export_confirmed = len(blocking_rows) == 0 and len(supported_unconfirmed) == 0 and len(confirmed) > 0

        if can_export_confirmed:
            headline = f"全部 {len(confirmed)} 行已完成证据核验与人工确认，门禁已解锁，可按当前模板导出确认版 Word。"
        elif not blocking_rows:
            headline = f"无高风险缺口与冲突！剩余 {len(supported_unconfirmed)} 行已有证据支撑，人工逐行确认后即可导出确认版。"
        elif not (missing_rows or mismatch_rows or review_rows):
            headline = (
                f"Agent 缺口分诊：{len(mandatory_negative)} 项★/实质性条款为负偏离，按招标文件将被判无效投标；"
                "补件无法解除，需换用满足该条款的产品或放弃投标（当前仅可导出草稿版）。"
            )
        else:
            # Same definition as the workbench chip: any row still carrying an OCR-doubt issue.
            ocr_doubt = sum(1 for r in state.rows if any(i.category == "ocr_warning" for i in r.issues))
            ocr_hint = f"（其中 {ocr_doubt} 项 OCR 存疑，需对照原件核对）" if ocr_doubt else ""
            star_hint = f"、{len(mandatory_negative)} 项★/实质性条款负偏离（将被判无效投标）" if mandatory_negative else ""
            headline = (
                f"Agent 缺口分诊：发现 {len(missing_rows)} 项缺材料、{len(mismatch_rows)} 项不符、"
                f"{len(review_rows)} 项待复核{ocr_hint}{star_hint}；建议优先补件触发局部重核（当前仅可导出草稿版）。"
            )

        return {
            "headline": headline,
            "blocking_count": len(blocking_rows),
            "blocking_row_ids": [r.row_id for r in blocking_rows],
            "unconfirmed_supported_count": len(supported_unconfirmed),
            "confirmed_count": len(confirmed),
            "can_export_confirmed": can_export_confirmed,
            "next_actions": next_actions,
        }

    def apply_supplement(
        self,
        project_id: str,
        *,
        builtin_supplement_id: Optional[str] = None,
        filename: Optional[str] = None,
        raw_content: Optional[str] = None,
        file_bytes: Optional[bytes] = None,
        use_llm: bool = False,
        use_ocr: bool = True,
    ) -> dict[str, Any]:
        """Apply a supplement package and selectively recalculate ONLY affected rows!"""
        state = self.store.load(project_id)
        if not state:
            raise KeyError(f"Project not found: {project_id}")

        new_facts: list[CompanyFact] = []
        model_used = "deterministic_rule_engine"
        processing_warnings: list[str] = []
        supp_log: dict[str, Any] = {}
        stored_name = ""

        if builtin_supplement_id:
            if builtin_supplement_id not in BUILTIN_SUPPLEMENTS:
                raise ValueError(f"Unknown built-in supplement: {builtin_supplement_id}")
            pack = BUILTIN_SUPPLEMENTS[builtin_supplement_id]
            doc_id = f"{pack['doc_id']}-{uuid4().hex[:4]}"
            doc_name = pack["doc_name"]
            existing_ver = max((d.version for d in state.docs), default=1)
            new_ver = existing_ver + 1
            for raw_f in pack["facts"]:
                old = state.facts.get(raw_f["fact_id"])
                f_ver = (old.doc_version + 1) if old else new_ver
                new_facts.append(
                    CompanyFact(
                        **raw_f,
                        doc_id=doc_id,
                        doc_name=doc_name,
                        doc_version=f_ver,
                        is_synthetic=True,
                    )
                )
            doc_summary = pack["description"]
        else:
            payload_bytes = file_bytes if file_bytes is not None else (raw_content or "").encode("utf-8")
            if not payload_bytes:
                raise ValueError("Supplement content is empty")
            doc_id = f"doc-upload-{uuid4().hex[:6]}"
            doc_name = Path(filename).name if filename else "上传补件资料.txt"
            doc_summary = f"用户上传补件：{doc_name}"
            supp_path, sha = save_uploaded_bytes(
                project_id,
                f"supplement-{doc_id}-{doc_name}",
                payload_bytes,
                upload_root=self.upload_root,
            )
            stored_name = supp_path.name
            new_facts, model_used = extract_company_facts_from_uploaded_doc(
                doc_name,
                payload_bytes,
                doc_id=doc_id,
                requirements=state.requirements,
                default_bidder=state.bidder_name,
                default_model=state.product_model,
                gateway=self.gateway,
                use_llm=use_llm,
                processing_warnings=processing_warnings,
                use_ocr=use_ocr,
                reading_log=supp_log,
            )
            if supp_log.get("ocr_pages"):
                doc_summary += f"；{len(supp_log['ocr_pages'])} 页扫描页/图片由 MiniCPM-OCR 1.0 实时识别"
            # A supplement is newer than every fact already on file, so it ranks as the latest evidence.
            supp_ver = max([d.version for d in state.docs] + [f.doc_version for f in state.facts.values()] + [1]) + 1
            for f in new_facts:
                f.doc_version = supp_ver

        if not new_facts:
            if processing_warnings:
                raise ValueError("补件未提取到企业事实：" + "；".join(processing_warnings))
            raise ValueError("未能从补件中提取到匹配当前项目条款编号（如 HN-T013、HN-R050）的企业事实")

        # Register supplement document; user uploads retain the original file hash.
        if builtin_supplement_id:
            sha = hashlib.sha256(
                json.dumps([f.model_dump() for f in new_facts], ensure_ascii=False, sort_keys=True).encode("utf-8")
            ).hexdigest()
        if processing_warnings:
            doc_summary += "；解析限制：" + "；".join(processing_warnings)
        supp_doc = DocumentRecord(
            doc_id=doc_id,
            role="supplement",
            name=doc_name,
            version=max((d.version for d in state.docs), default=1) + 1,
            sha256=sha,
            is_synthetic=bool(builtin_supplement_id),
            page_count=supp_log.get("page_count") or 0,
            stored_name=stored_name,
            summary=doc_summary,
        )
        state.docs.append(supp_doc)

        # Upsert facts and compute EXACT impacted requirement IDs
        affected_req_ids: set[str] = set()
        for f in new_facts:
            old = state.facts.get(f.fact_id)
            if old:
                affected_req_ids.update(old.target_req_ids)
            state.facts[f.fact_id] = f
            affected_req_ids.update(f.target_req_ids)

        # Selectively recalculate ONLY affected rows; untouched rows & human edits remain untouched!
        changes: list[dict[str, Any]] = []
        affected_row_ids: list[str] = []
        preserved_untouched_rows = 0

        for idx, row in enumerate(state.rows):
            if row.req_id not in affected_req_ids:
                preserved_untouched_rows += 1
                continue
            req = state.requirements[row.req_id]
            before_status = row.status.value
            before_confirmed = bool(row.confirmed_at)
            matched = match_facts_for_requirement(req, state.facts)
            # If evidence changed on an unedited row, refresh draft; if user edited, preserve their text unless empty!
            llm_draft, draft_model = self.gateway.draft_grounded_response(req, draft_facts(state, req, matched), use_llm=use_llm)
            self._judge(state, row, req, matched, use_llm)
            updated_row = evaluate_row(
                state,
                row,
                req,
                matched,
                llm_draft=llm_draft,
                llm_model_name=draft_model if draft_model != "deterministic_rule_engine" else model_used,
            )
            state.rows[idx] = updated_row
            affected_row_ids.append(updated_row.row_id)
            changes.append(
                {
                    "row_id": updated_row.row_id,
                    "req_id": updated_row.req_id,
                    "before_status": before_status,
                    "after_status": updated_row.status.value,
                    "confirmation_invalidated": before_confirmed and updated_row.needs_recheck,
                    "issues_remaining": len(updated_row.issues),
                }
            )

        triage = self.compute_gap_triage(state)
        self._add_step(
            state,
            AgentStage.SUPPLEMENT_RECHECK,
            "incremental_supplement_recheck",
            (
                f"已导入补件《{doc_name}》，通过依赖图仅局部重核 {len(affected_row_ids)} 行，"
                f"保留其余 {preserved_untouched_rows} 行人工状态不变。{triage['headline']}"
            ),
            status="waiting_user" if not triage["can_export_confirmed"] else "completed",
            model_used=model_used,
            target_row_ids=affected_row_ids,
            details={"doc_id": doc_id, "changes": changes, "preserved_rows": preserved_untouched_rows},
        )
        if triage["can_export_confirmed"]:
            state.current_stage = AgentStage.EXPORT_READY
        if processing_warnings:
            self._add_step(
                state,
                AgentStage.SUPPLEMENT_RECHECK,
                "supplement_extraction_warning",
                "补件解析范围存在明确限制：" + "；".join(processing_warnings),
                status="waiting_user",
                target_row_ids=affected_row_ids,
                details={"warnings": processing_warnings, "is_complete": False},
            )

        self.store.save(state)
        return {
            "state": state,
            "changes": changes,
            "preserved_untouched_rows": preserved_untouched_rows,
            "triage": triage,
        }

    def _judge(self, state: ProjectState, row: ResponseRow, req: RequirementItem, matched: list, use_llm: bool) -> None:
        """Ask MiniCPM for a quoted judgement of model and figure, unless the one on the row still holds."""
        bid_model = (state.product_model or "").strip()
        if not use_llm or not matched or not bid_model:
            return
        if row.evidence_judgement and row.evidence_judgement.get("key") == judgement_key(req, matched, bid_model):
            return
        judgement = judge_evidence(self.gateway, req, matched, bid_model)
        if judgement is not None:
            row.evidence_judgement = judgement

    def set_product_model(
        self, project_id: str, product_model: str, *, use_llm: bool = True, judge_budget: int = 20
    ) -> ProjectState:
        """Set (or correct) the bid's 所投型号 and re-check every row against it.

        Every row's answer is about this model, so earlier confirmations no longer hold.
        """
        state = self.store.load(project_id)
        if not state:
            raise KeyError(f"Project not found: {project_id}")
        model = (product_model or "").strip()
        if not model:
            raise ValueError("所投型号不能为空")
        old = state.product_model
        if model == old:
            return state
        state.product_model = model
        # Re-judge the rows judged before, then ★/▲ clauses first, within a budget: this runs in one request.
        ranked = sorted(
            (r for r in state.rows if wants_judgement(state.requirements[r.req_id])),
            key=lambda r: (r.evidence_judgement is None, not (r.is_mandatory or r.is_triangle)),
        )
        judge_ids = {r.row_id for r in ranked[: max(0, judge_budget)]} if use_llm else set()
        for idx, row in enumerate(state.rows):
            req = state.requirements[row.req_id]
            matched = match_facts_for_requirement(req, state.facts)
            if not row.user_edited and (not row.product_model or row.product_model == old):
                row.product_model = model
            if row.confirmed_at:
                row.confirmed_by = None
                row.confirmed_at = None
                row.confirmed_evidence_hash = None
                row.confirmed_response_hash = None
                row.needs_recheck = True
                row.recheck_reason = f"所投型号已由【{old or '未填写'}】改为【{model}】，旧版人工确认自动失效，需重新复核确认。"
            self._judge(state, row, req, matched, row.row_id in judge_ids)
            state.rows[idx] = evaluate_row(state, row, req, matched)
        triage = self.compute_gap_triage(state)
        self._add_step(
            state,
            AgentStage.VERIFY_RULES,
            "set_product_model",
            f"所投型号设为【{model}】，已按新型号重新核对全部 {len(state.rows)} 行。{triage['headline']}",
        )
        return self.store.save(state)

    def update_row(
        self,
        project_id: str,
        row_id: str,
        *,
        user_response: Optional[str] = None,
        deviation: Optional[str] = None,
        deviation_note: Optional[str] = None,
        product_model: Optional[str] = None,
    ) -> ProjectState:
        """Save user edits to a response row and re-run deterministic guardrails (e.g. anti-copy-paste!)."""
        state = self.store.load(project_id)
        if not state:
            raise KeyError(f"Project not found: {project_id}")

        target_idx = next((i for i, r in enumerate(state.rows) if r.row_id == row_id), None)
        if target_idx is None:
            raise KeyError(f"Row not found: {row_id}")

        row = state.rows[target_idx]
        req = state.requirements[row.req_id]
        matched = match_facts_for_requirement(req, state.facts)

        if user_response is not None:
            row.user_response = user_response
        if deviation is not None:
            row.deviation = deviation
        if deviation_note is not None:
            row.deviation_note = deviation_note
        if product_model is not None:
            row.product_model = product_model

        row.user_edited = True
        # Editing invalidates any prior confirmation so reviewer must re-confirm the edited version
        row.confirmed_by = None
        row.confirmed_at = None
        row.confirmed_evidence_hash = None
        row.confirmed_response_hash = None

        row = evaluate_row(state, row, req, matched)
        state.rows[target_idx] = row
        return self.store.save(state)

    def confirm_row(
        self,
        project_id: str,
        row_id: str,
        *,
        actor: str = "售前复核员",
        allow_negative_deviation: bool = False,
        review_note: str = "",
    ) -> ProjectState:
        """Human confirmation gate for a response row.

        Enforces strict non-hallucination rules:
        - Never confirm empty response;
        - Never confirm verbatim copy-paste (>=85% similarity to tender text);
        - Never confirm missing/mismatch row as '无偏差'/'响应' (only allowed if explicitly declared 负偏差/负偏离!).
        """
        state = self.store.load(project_id)
        if not state:
            raise KeyError(f"Project not found: {project_id}")

        target_idx = next((i for i, r in enumerate(state.rows) if r.row_id == row_id), None)
        if target_idx is None:
            raise KeyError(f"Row not found: {row_id}")

        row = state.rows[target_idx]
        req = state.requirements[row.req_id]
        matched = match_facts_for_requirement(req, state.facts)

        effective_resp = (row.user_response or "").strip()
        if not effective_resp:
            raise ValueError("投标技术指标为空，不得确认；请先补充企业依据或如实填写偏差说明。")

        sim = compute_copy_paste_similarity(req.raw_text, effective_resp)
        if sim >= 0.85:
            raise ValueError(
                f"当前响应文本与招标原文相似度高达 {sim:.0%}，存在按第51页注作无效投标风险，请改写为所投产品实际指标后再确认。"
            )

        if any(i.code == BID_MODEL_MISSING for i in row.issues):
            raise ValueError("未填写所投型号，本条证明材料无法核对型号，不能确认；请先在项目顶部填写所投型号。")

        is_negative = row.deviation in {"负偏差", "负偏离"}
        blocking_issues = [
            i
            for i in row.issues
            if i.category in {"missing_material", "mismatch"} and i.severity == "high"
        ]
        if blocking_issues and not (allow_negative_deviation and is_negative):
            raise ValueError(
                "当前行仍存在缺材料或型号/主体/参数不符，禁止确认为无偏差；请先补件重核，或如实标注“负偏差”并勾选如实申报确认。"
            )

        if row.deviation == "待补充":
            raise ValueError("偏差状态仍为“待补充”，请明确选择无偏差/正偏差/负偏差（或响应/正偏离/负偏离）后再确认。")

        review_issues = [
            i
            for i in row.issues
            if i.category in {"needs_review", "ocr_warning", "stale_confirmation"}
        ]
        if review_issues and not review_note.strip():
            raise ValueError("当前行仍存在来源、OCR或变更复核警示，请填写具体复核备注后再确认。")

        row.confirmed_by = actor
        row.confirmed_at = utc_now()
        row.confirmed_evidence_hash = compute_evidence_hash(matched)
        row.needs_recheck = False
        row.recheck_reason = ""
        row.deviation_note = finalize_deviation_note(row.deviation_note, is_negative=is_negative)
        if review_note.strip():
            row.deviation_note = f"{row.deviation_note}｜复核备注：{review_note.strip()}".strip("｜")
        row.issues = [i for i in row.issues if i.category not in {"stale_confirmation", "needs_review", "ocr_warning"}]
        row.confirmed_response_hash = compute_response_hash(row)
        row.status = RowStatus.CONFIRMED
        state.rows[target_idx] = row

        triage = self.compute_gap_triage(state)
        self._add_step(
            state,
            AgentStage.EXPORT_READY if triage["can_export_confirmed"] else AgentStage.HUMAN_CONFIRMATION,
            "human_confirm_row",
            f"复核人 {actor} 已确认 {row.req_id}（偏差：{row.deviation}）。{triage['headline']}",
            status="completed" if triage["can_export_confirmed"] else "waiting_user",
            target_row_ids=[row.row_id],
            details={"actor": actor, "deviation": row.deviation, "evidence_hash": row.confirmed_evidence_hash},
        )
        return self.store.save(state)

    def redraft_row_with_minicpm(self, project_id: str, row_id: str) -> dict[str, Any]:
        """Explicitly invoke local MiniCPM (MiniCPM5-15B-A2.5B / 2B) to redraft a single row from verified facts."""
        state = self.store.load(project_id)
        if not state:
            raise KeyError(f"Project not found: {project_id}")

        target_idx = next((i for i, r in enumerate(state.rows) if r.row_id == row_id), None)
        if target_idx is None:
            raise KeyError(f"Row not found: {row_id}")

        row = state.rows[target_idx]
        req = state.requirements[row.req_id]
        matched = match_facts_for_requirement(req, state.facts)
        if not matched:
            raise ValueError("该行尚无关联的企业事实，模型禁止无据编造草稿；请先上传补件。")

        draft, model_used = self.gateway.draft_grounded_response(req, draft_facts(state, req, matched), use_llm=True)
        self._judge(state, row, req, matched, True)
        row.user_edited = False
        row = evaluate_row(state, row, req, matched, llm_draft=draft, llm_model_name=model_used)
        state.rows[target_idx] = row
        declined = any(i.code == "LLM_DECLINED_INSUFFICIENT_FACTS" for i in row.issues)
        self._add_step(
            state,
            AgentStage.EXTRACT_AND_MATCH,
            "redraft_row_with_minicpm",
            (
                f"模型（{model_used}）判断 {len(matched)} 条企业事实不足以支撑 {row.req_id}，未采用其输出；已回落为企业事实原文并转人工复核。"
                if declined
                else f"已基于 {len(matched)} 条企业事实重新起草 {row.req_id} 响应草稿（引擎：{model_used}）。"
            ),
            model_used=model_used,
            target_row_ids=[row.row_id],
        )
        self.store.save(state)
        return {"state": state, "row": row, "model_used": model_used}
