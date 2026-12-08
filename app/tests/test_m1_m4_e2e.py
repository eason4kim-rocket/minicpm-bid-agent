"""End-to-end tests verifying roadmap M0–M4 acceptance criteria."""

from __future__ import annotations

from pathlib import Path
import hashlib
import json
import sys

import pytest
from docx import Document
from fastapi.testclient import TestClient

APP_SRC = Path(__file__).resolve().parents[1] / "src"
if str(APP_SRC) not in sys.path:
    sys.path.insert(0, str(APP_SRC))

from bid_agent.agent import BidAgentOrchestrator
from bid_agent.exporters import compute_export_preflight, export_project_bundle
from bid_agent.ingestion import (
    extract_company_facts_from_uploaded_doc,
    extract_requirements_from_uploaded_fragments,
)
from bid_agent.model_gateway import LocalMiniCPMGateway
from bid_agent.models import DocumentFragment, RowStatus, SourceStatus
from bid_agent.rules import compute_evidence_hash, evaluate_row, is_llm_declined_draft, match_facts_for_requirement
from bid_agent.ocr_index import (
    load_ocr_fragments_for_pages,
    normalize_ocr_text,
    render_fragment_crop_png,
    verify_candidate_citation,
)
from bid_agent.server import create_app
from bid_agent.storage import ProjectStore


def test_m1_provenance_printed_vs_pdf_page_and_ocr_warnings():
    # Shaanxi page 97 has printed page 95!
    frags, printed = load_ocr_fragments_for_pages("shaanxi-equipment", [97], "doc-sx")
    assert printed[97] == 95
    assert any(f.pdf_page == 97 and f.printed_page == 95 for f in frags.values())

    # Unknown fragment ID and rewritten quote both become UNVERIFIED_SOURCE
    st_unknown, _ = verify_candidate_citation("shaanxi-equipment:p097:r999", "技术指标偏离表", frags)
    assert st_unknown == SourceStatus.UNVERIFIED_SOURCE

    any_fid = next(iter(frags))
    st_rewritten, _ = verify_candidate_citation(any_fid, "这是一段被模型完全改写且原文不存在的话", frags)
    assert st_rewritten == SourceStatus.UNVERIFIED_SOURCE

    # Math normalization separated from OCR l/1 suspicion
    norm_math, notes_math, warn_math = normalize_ocr_text(r"光通量 $\geq$ 1200 lm")
    assert "≥" in norm_math
    assert any("数学符号" in n for n in notes_math)
    assert warn_math == []

    norm_err, _, warn_err = normalize_ocr_text("系统光效≥121m/w")
    assert "≥121m/w" in norm_err  # raw number never silently mutated!
    assert len(warn_err) >= 1


def test_m2_m3_m4_full_henan_closed_loop(tmp_path: Path):
    store = ProjectStore(db_path=tmp_path / "test.sqlite3")
    orch = BidAgentOrchestrator(store=store)

    state = orch.create_project(scope_mode="hn_core_demo")
    rows_by_req = {r.req_id: r for r in state.rows}

    # Verify distinct initial statuses (M0/M2 acceptance)
    assert rows_by_req["HN-T001"].status == RowStatus.SUPPORTED
    assert rows_by_req["HN-T047"].status == RowStatus.SUPPORTED
    assert rows_by_req["HN-T013"].status == RowStatus.MISSING_MATERIAL
    assert rows_by_req["HN-T013"].deviation == "待补充"  # Never auto-filled as 无偏差!
    assert rows_by_req["HN-T024"].status == RowStatus.MISMATCH  # V2.0 model mismatch
    assert rows_by_req["HN-R050"].status == RowStatus.MISMATCH  # 24m < 36m
    assert rows_by_req["HN-R042"].status == RowStatus.MISSING_MATERIAL  # 6yr scoring separate from 36m
    assert rows_by_req["HN-R040"].status == RowStatus.MISSING_MATERIAL
    assert rows_by_req["HN-R039"].status == RowStatus.MISMATCH  # affiliate holder mismatch
    assert rows_by_req["HN-T049"].status == RowStatus.NEEDS_REVIEW  # ambiguous condition

    # M3 acceptance: HN-R040 explicitly flags BOTH acceptance report & invoice lookup missing
    r040_msg = " ".join(i.message for i in rows_by_req["HN-R040"].issues)
    assert "验收报告" in r040_msg and "发票查验" in r040_msg

    # Verify real PDF crop PNG rendering on a bound OCR fragment
    t001_req = state.requirements["HN-T001"]
    assert t001_req.source_status == SourceStatus.BOUND
    png = render_fragment_crop_png(state.fragments[t001_req.fragment_ids[0]])
    assert png[:8] == b"\x89PNG\r\n\x1a\n"

    # Anti-copy-paste guard blocks confirming verbatim tender copy
    state = orch.update_row(
        state.project_id,
        rows_by_req["HN-T001"].row_id,
        user_response=t001_req.raw_text,
        deviation="无偏差",
    )
    with pytest.raises(ValueError, match="相似度"):
        orch.confirm_row(state.project_id, rows_by_req["HN-T001"].row_id)

    # Restore real grounded response and confirm HN-T001 and HN-T047 (with custom edit on HN-T047)
    state = orch.update_row(
        state.project_id,
        rows_by_req["HN-T001"].row_id,
        user_response="所投XH-YB-V3.2提供门诊费用多维分析模块，按险种/科室/医师汇总导出（白皮书第4页）。",
        deviation="无偏差",
    )
    state = orch.confirm_row(state.project_id, rows_by_req["HN-T001"].row_id, actor="张工")

    custom_t047_text = "【人工定稿】XH-YB-V3.2 拒付答辩中心自动按医嘱医师分派并支持管理员改派（已核对白皮书p.13）。"
    state = orch.update_row(
        state.project_id,
        rows_by_req["HN-T047"].row_id,
        user_response=custom_t047_text,
        deviation="无偏差",
    )
    state = orch.confirm_row(state.project_id, rows_by_req["HN-T047"].row_id, actor="张工")

    # Confirmed export must be BLOCKED while gaps remain
    with pytest.raises(ValueError, match="确认版导出门禁拦截"):
        export_project_bundle(state, mode="confirmed", export_root=tmp_path / "exports")

    # Draft export must SUCCEED with exact 6-column merged header HN-F02 Word table
    draft_rec, draft_dir = export_project_bundle(state, mode="draft", export_root=tmp_path / "exports")
    doc = Document(draft_dir / draft_rec.docx_name)
    assert len(doc.tables) == 1
    assert len(doc.tables[0].columns) == 6
    assert doc.tables[0].cell(0, 0).text.strip() == "序号"
    assert doc.tables[0].cell(1, 2).text.strip() == "招标技术要求"
    assert doc.tables[0].cell(1, 3).text.strip() == "投标技术指标"

    # Apply Supplement 1 (tech + warranty) & Supplement 2 (performance 4-piece + bidder copyright)
    res1 = orch.apply_supplement(state.project_id, builtin_supplement_id="supp_01_tech_warranty")
    assert {c["req_id"] for c in res1["changes"]} == {"HN-T013", "HN-T024", "HN-R050", "HN-R042"}
    assert res1["preserved_untouched_rows"] == 5

    res2 = orch.apply_supplement(state.project_id, builtin_supplement_id="supp_02_performance_proof")
    assert {c["req_id"] for c in res2["changes"]} == {"HN-R040", "HN-R039"}

    # Apply Supplement 3 (updates ONLY HN-T001) -> HN-T001 old confirmation invalidated, HN-T047 untouched!
    res3 = orch.apply_supplement(state.project_id, builtin_supplement_id="supp_03_spec_revision")
    assert len(res3["changes"]) == 1
    assert res3["changes"][0]["req_id"] == "HN-T001"
    assert res3["changes"][0]["confirmation_invalidated"] is True

    state_after = res3["state"]
    rows_after = {r.req_id: r for r in state_after.rows}
    assert rows_after["HN-T001"].status == RowStatus.NEEDS_REVIEW
    assert rows_after["HN-T001"].needs_recheck is True
    assert rows_after["HN-T047"].status == RowStatus.CONFIRMED
    assert rows_after["HN-T047"].user_response == custom_t047_text  # Untouched human edit preserved!

    # Resolve HN-T049 & re-confirm all remaining rows -> confirmed export gate UNLOCKS!
    for r in state_after.rows:
        if r.status != RowStatus.CONFIRMED:
            if r.deviation == "待补充":
                orch.update_row(state.project_id, r.row_id, deviation="无偏差")
            orch.confirm_row(
                state.project_id,
                r.row_id,
                actor="张工",
                review_note="已核对招标原件、企业资料及本次响应变更",
            )

    final_state = store.load(state.project_id)
    assert final_state is not None
    preflight = compute_export_preflight(final_state)
    assert preflight["can_export_confirmed"] is True

    conf_rec, conf_dir = export_project_bundle(final_state, mode="confirmed", export_root=tmp_path / "exports")
    assert (conf_dir / conf_rec.docx_name).is_file()
    assert (conf_dir / conf_rec.xlsx_name).is_file()
    assert (conf_dir / conf_rec.checklist_name).is_file()
    assert len(conf_rec.sha256_manifest) == 4


def test_m4_shaanxi_8_column_regression_and_hn_full_85(tmp_path: Path):
    store = ProjectStore(db_path=tmp_path / "test2.sqlite3")
    orch = BidAgentOrchestrator(store=store)

    # Shaanxi 8-column cross-template regression + SX-T177 OCR warning
    sx = orch.create_project(scope_mode="sx_regression")
    sx_rows = {r.req_id: r for r in sx.rows}
    assert sx.requirements["SX-T177"].source_status == SourceStatus.OCR_WARNING
    assert sx_rows["SX-T177"].status == RowStatus.NEEDS_REVIEW

    rec, out_dir = export_project_bundle(sx, mode="draft", export_root=tmp_path / "exports")
    doc = Document(out_dir / rec.docx_name)
    assert len(doc.tables[0].columns) == 8
    assert doc.tables[0].cell(0, 2).text.strip() == "型号"
    assert doc.tables[0].cell(0, 7).text.strip() == "佐证资料说明（如有）"

    # Full 85 Henan technical inventory + 4 curated clauses = 89 rows
    hn85 = orch.create_project(scope_mode="hn_full_85")
    assert len(hn85.rows) == 89
    rec85, dir85 = export_project_bundle(hn85, mode="draft", export_root=tmp_path / "exports")
    doc85 = Document(dir85 / rec85.docx_name)
    assert len(doc85.tables[0].rows) == 2 + 89  # 2 merged header rows + 89 data rows


def test_fastapi_endpoints_end_to_end(tmp_path: Path):
    app = create_app(
        store=ProjectStore(db_path=tmp_path / "api.sqlite3"),
        export_root=tmp_path / "api_exports",
    )
    client = TestClient(app)

    h = client.get("/api/health")
    assert h.status_code == 200
    assert h.json()["status"] == "ok"

    created = client.post("/api/projects", json={"scope_mode": "hn_core_demo"})
    assert created.status_code == 200
    payload = created.json()
    pid = payload["project"]["project_id"]
    first_req = payload["project"]["requirements"]["HN-T001"]
    frag_id = first_req["fragment_ids"][0]

    crop = client.get(f"/api/projects/{pid}/fragments/{frag_id}/crop.png")
    assert crop.status_code == 200
    assert crop.headers["content-type"] == "image/png"

    supp = client.post(
        f"/api/projects/{pid}/supplements/builtin",
        json={"supplement_id": "supp_01_tech_warranty"},
    )
    assert supp.status_code == 200
    assert len(supp.json()["changes"]) == 4

    exp = client.post(f"/api/projects/{pid}/export", json={"mode": "draft"})
    assert exp.status_code == 200
    exp_rec = exp.json()["latest_export"]
    dl = client.get(f"/api/projects/{pid}/exports/{exp_rec['export_id']}/{exp_rec['docx_name']}")
    assert dl.status_code == 200
    assert len(dl.content) > 5000


def test_arbitrary_tender_pdf_and_docx_company_upload(tmp_path: Path):
    import io

    app = create_app(
        store=ProjectStore(db_path=tmp_path / "upload.sqlite3"),
        export_root=tmp_path / "upload_exports",
        upload_root=tmp_path / "uploads",
    )
    client = TestClient(app)

    # Use real Henan PDF uploaded as an arbitrary custom tender PDF (pages 33-34)
    pdf_path = Path(__file__).resolve().parents[2] / "research" / "sources" / "henan-software.pdf"
    pdf_bytes = pdf_path.read_bytes()

    # Build a synthetic .docx enterprise spec matching outpatient/inpatient fee stats
    comp_doc = Document()
    comp_doc.add_paragraph(
        "所投星河医保智能管理平台（XH-YB-V3.2）门诊费用统计模块支持按险种类别、机构、科室、医生及日期多维筛选统计各科室门诊费用并导出台账。"
    )
    comp_buf = io.BytesIO()
    comp_doc.save(comp_buf)

    res = client.post(
        "/api/projects/upload",
        data={
            "page_range": "33-34",
            "template_id": "HN-F02",
            "product_model": "XH-YB-V3.2",
            "bidder_name": "测试企业",
        },
        files=[
            ("tender_file", ("custom-tender.pdf", pdf_bytes, "application/pdf")),
            (
                "company_files",
                (
                    "company-spec.docx",
                    comp_buf.getvalue(),
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                ),
            ),
        ],
    )
    assert res.status_code == 200, res.text
    payload = res.json()
    proj = payload["project"]
    pid = proj["project_id"]
    assert proj["scope_mode"] == "uploaded_custom"
    assert len(proj["rows"]) >= 5
    # At least one row matched the uploaded DOCX spec, while others stay missing_material!
    statuses = {r["status"] for r in proj["rows"]}
    assert "supported" in statuses
    assert "missing_material" in statuses

    # Verify live red-box PNG crop works directly on the USER-UPLOADED PDF!
    first_req_id = proj["rows"][0]["req_id"]
    frag_id = proj["requirements"][first_req_id]["fragment_ids"][0]
    crop = client.get(f"/api/projects/{pid}/fragments/{frag_id}/crop.png")
    assert crop.status_code == 200
    assert crop.content[:8] == b"\x89PNG\r\n\x1a\n"

    # Upload a .docx supplement targeting an unmatched row and verify incremental recheck!
    missing_row = next(r for r in proj["rows"] if r["status"] == "missing_material")
    supp_doc = Document()
    supp_doc.add_paragraph(
        f"针对条款 {missing_row['req_id']}：所投 XH-YB-V3.2 已完整支持该项功能，附第三方测试报告第6页实测截图。"
    )
    supp_buf = io.BytesIO()
    supp_doc.save(supp_buf)
    supp_res = client.post(
        f"/api/projects/{pid}/supplements/upload",
        files={
            "file": (
                "supplement.docx",
                supp_buf.getvalue(),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert supp_res.status_code == 200, supp_res.text
    assert any(c["req_id"] == missing_row["req_id"] and c["after_status"] == "supported" for c in supp_res.json()["changes"])

    supplemented_project = supp_res.json()["project"]
    supplement_record = supplemented_project["docs"][-1]
    assert supplement_record["is_synthetic"] is False
    assert supplement_record["sha256"] == hashlib.sha256(supp_buf.getvalue()).hexdigest()
    saved_originals = [
        p for p in (tmp_path / "uploads" / pid).glob("supplement-*")
        if p.read_bytes() == supp_buf.getvalue()
    ]
    assert len(saved_originals) == 1
    supplement_facts = [
        f for f in supplemented_project["facts"].values()
        if f["doc_id"] == supplement_record["doc_id"]
    ]
    assert supplement_facts and all(f["is_synthetic"] is False for f in supplement_facts)


def test_p0_redraft_invalidates_confirmation_and_export_detects_tamper(tmp_path: Path, monkeypatch):
    orch = BidAgentOrchestrator(store=ProjectStore(db_path=tmp_path / "redraft.sqlite3"))
    state = orch.create_project(scope_mode="hn_core_demo")
    row = next(r for r in state.rows if r.req_id == "HN-T001")
    state = orch.confirm_row(state.project_id, row.row_id, actor="复核员")
    confirmed_row = next(r for r in state.rows if r.req_id == "HN-T001")
    assert confirmed_row.confirmed_response_hash

    original_response = confirmed_row.user_response
    confirmed_row.user_response += "（未经复核的外部改动）"
    preflight = compute_export_preflight(state)
    assert preflight["can_export_confirmed"] is False
    assert "HN-T001" in preflight["recheck"]
    confirmed_row.user_response = original_response

    monkeypatch.setattr(
        orch.gateway,
        "draft_grounded_response",
        lambda req, matched, use_llm=False: (
            "所投 XH-YB-V3.2 门诊费用统计响应已依据企业白皮书第4页重新核对并改写。",
            "minicpm_local_regression",
        ),
    )
    result = orch.redraft_row_with_minicpm(state.project_id, row.row_id)
    redrafted = result["row"]
    assert redrafted.user_response != original_response
    assert redrafted.confirmed_at is None
    assert redrafted.confirmed_response_hash is None
    assert redrafted.needs_recheck is True
    assert redrafted.status == RowStatus.NEEDS_REVIEW
    assert any(i.code == "STALE_CONFIRMATION" for i in redrafted.issues)


def test_p0_numeric_requirement_without_actual_value_is_not_supported(tmp_path: Path):
    orch = BidAgentOrchestrator(store=ProjectStore(db_path=tmp_path / "numeric.sqlite3"))
    state = orch.create_project(scope_mode="hn_core_demo")
    req = state.requirements["HN-R050"]
    row = next(r for r in state.rows if r.req_id == req.req_id)
    matched = match_facts_for_requirement(req, state.facts)
    assert matched and req.numeric_spec
    for fact in matched:
        fact.metric_value = None
        fact.metric_unit = None

    evaluated = evaluate_row(state, row, req, matched)
    assert evaluated.status == RowStatus.MISSING_MATERIAL
    assert any(i.code == "NUMERIC_VALUE_MISSING" for i in evaluated.issues)


def test_p0_evidence_hash_covers_excerpt_and_extra_metrics(tmp_path: Path):
    orch = BidAgentOrchestrator(store=ProjectStore(db_path=tmp_path / "hash.sqlite3"))
    state = orch.create_project(scope_mode="hn_core_demo")
    fact = next(iter(state.facts.values()))
    original_hash = compute_evidence_hash([fact])
    changed_excerpt = fact.model_copy(update={"raw_excerpt": fact.raw_excerpt + "新增出处内容"})
    changed_metrics = fact.model_copy(update={"extra_metrics": {**fact.extra_metrics, "authorization_scope": "changed"}})
    assert compute_evidence_hash([changed_excerpt]) != original_hash
    assert compute_evidence_hash([changed_metrics]) != original_hash


def test_p0_high_risk_confirmation_requires_audit_note(tmp_path: Path):
    orch = BidAgentOrchestrator(store=ProjectStore(db_path=tmp_path / "review.sqlite3"))
    state = orch.create_project(scope_mode="sx_regression")
    row = next(r for r in state.rows if r.req_id == "SX-T177")
    state = orch.update_row(state.project_id, row.row_id, deviation="响应")
    with pytest.raises(ValueError, match="复核备注"):
        orch.confirm_row(state.project_id, row.row_id)

    state = orch.confirm_row(
        state.project_id,
        row.row_id,
        actor="复核员",
        review_note="已对照PDF原件确认lm/w单位及实际响应数值",
    )
    confirmed = next(r for r in state.rows if r.req_id == "SX-T177")
    assert confirmed.status == RowStatus.CONFIRMED
    assert "已对照PDF原件" in confirmed.deviation_note
    assert "请人工复核" not in confirmed.deviation_note
    assert confirmed.confirmed_response_hash


def test_confirm_strips_workflow_placeholder_notes(tmp_path: Path):
    orch = BidAgentOrchestrator(store=ProjectStore(db_path=tmp_path / "notes.sqlite3"))
    state = orch.create_project(scope_mode="hn_core_demo")

    supported = next(r for r in state.rows if r.status == RowStatus.SUPPORTED)
    assert supported.deviation_note.endswith("（待人工最终确认）")
    state = orch.confirm_row(state.project_id, supported.row_id, actor="复核员")
    row = next(r for r in state.rows if r.row_id == supported.row_id)
    assert row.deviation_note.startswith("依据：")
    assert "待人工最终确认" not in row.deviation_note

    # Saved state must not drift: preflight sees no tampering after the note rewrite.
    assert row.req_id not in compute_export_preflight(store_state := orch.store.load(state.project_id))["recheck"]
    assert store_state is not None

    missing = next(r for r in state.rows if r.status == RowStatus.MISSING_MATERIAL)
    state = orch.update_row(
        state.project_id, missing.row_id, user_response="暂未提供该项实际能力证明材料", deviation="负偏差"
    )
    state = orch.confirm_row(
        state.project_id,
        missing.row_id,
        actor="复核员",
        allow_negative_deviation=True,
        review_note="确认暂无佐证，按负偏差如实申报",
    )
    row = next(r for r in state.rows if r.row_id == missing.row_id)
    assert row.status == RowStatus.CONFIRMED
    assert "不得自动标注无偏差" not in row.deviation_note
    assert "如实申报负偏差" in row.deviation_note
    assert row.deviation_note.endswith("复核备注：确认暂无佐证，按负偏差如实申报")


def test_docx_export_is_a4_with_consistent_column_widths(tmp_path: Path):
    from docx.oxml.ns import qn
    from docx.shared import Cm, Emu

    orch = BidAgentOrchestrator(store=ProjectStore(db_path=tmp_path / "a4.sqlite3"))
    # HN-F02 has a two-row merged header; SX-F01 a single header row.
    for scope, landscape, header_rows in [("hn_core_demo", False, 2), ("sx_regression", True, 1)]:
        state = orch.create_project(scope_mode=scope)
        rec, out_dir = export_project_bundle(state, mode="draft", export_root=tmp_path / "exports")
        doc = Document(out_dir / rec.docx_name)
        sec = doc.sections[0]
        short, long_ = sorted([sec.page_width, sec.page_height])
        assert abs(short - Cm(21.0)) < Cm(0.05) and abs(long_ - Cm(29.7)) < Cm(0.05)
        assert (sec.page_width > sec.page_height) is landscape

        tbl = doc.tables[0]._tbl
        grid = [int(g.get(qn("w:w"))) for g in tbl.tblGrid.findall(qn("w:gridCol"))]
        assert int(tbl.tblPr.find(qn("w:tblW")).get(qn("w:w"))) == sum(grid)
        usable = sec.page_width - sec.left_margin - sec.right_margin
        assert sum(grid) <= Emu(usable).twips
        for tr in tbl.tr_lst:
            col = 0
            for tc in tr.tc_lst:
                span = tc.grid_span
                assert tc.width.twips == pytest.approx(sum(grid[col : col + span]), abs=2)
                col += span
            assert col == len(grid)

        # Long tables paginate cleanly: header rows repeat on every page and no row splits across pages.
        trs = tbl.tr_lst
        is_header = [tr.trPr is not None and tr.trPr.find(qn("w:tblHeader")) is not None for tr in trs]
        assert is_header == [True] * header_rows + [False] * (len(trs) - header_rows)
        assert all(tr.trPr is not None and tr.trPr.find(qn("w:cantSplit")) is not None for tr in trs)


def test_p0_extraction_limits_and_fact_ids_are_explicit(tmp_path: Path):
    fragments = {}
    for idx in range(1, 4):
        text = f"{idx}、必须提供不少于三项真实功能参数并出具完整测试材料。"
        fragment_id = f"upload-test:p001:r{idx:03d}"
        fragments[fragment_id] = DocumentFragment(
            fragment_id=fragment_id,
            doc_id="doc-tender-test",
            source_id="upload-test",
            pdf_page=1,
            region_id=f"r{idx:03d}",
            raw_text=text,
            normalized_text=text,
        )

    warnings = []
    reqs = extract_requirements_from_uploaded_fragments(
        fragments,
        "upload-test",
        max_items=2,
        processing_warnings=warnings,
    )
    assert len(reqs) == 2
    assert warnings and "不是完整条款清单" in warnings[0]

    req_id = next(iter(reqs))
    content = f"针对条款 {req_id}：所投 AB-123 已支持对应功能并附实际测试记录。".encode()
    facts_a, _ = extract_company_facts_from_uploaded_doc(
        "a.txt", content, "doc-a", reqs,
        default_bidder="测试企业", default_model="AB-123",
    )
    facts_b, _ = extract_company_facts_from_uploaded_doc(
        "b.txt", content, "doc-b", reqs,
        default_bidder="测试企业", default_model="AB-123",
    )
    assert len(facts_a) == len(facts_b) == 1
    assert facts_a[0].fact_id != facts_b[0].fact_id
    assert facts_a[0].raw_excerpt in content.decode()


def test_p0_llm_fact_excerpt_validation_and_limit_warnings(monkeypatch):
    gateway = LocalMiniCPMGateway()
    monkeypatch.setattr(gateway, "health_status", lambda: {"llm": {"online": True}})
    model_payload = {
        "facts": [{
            "target_req_ids": ["HN-T001"],
            "summary": "不成立的模型短摘",
            "actual_response_spec": "XH-YB-V3.2 支持门诊费用统计",
            "raw_excerpt": "这段文字并不存在于企业原件",
        }]
    }
    monkeypatch.setattr(
        gateway,
        "chat_completion",
        lambda *args, **kwargs: (json.dumps(model_payload, ensure_ascii=False), "minicpm_local_test"),
    )
    raw_text = "针对条款 HN-T001：所投 XH-YB-V3.2 支持门诊费用统计并附白皮书。" + "补充材料" * 1100
    req_ids = ["HN-T001", *[f"UP-R{i:03d}" for i in range(2, 32)]]
    warnings = []
    facts, engine = gateway.extract_facts_from_free_text(
        raw_text,
        "doc-upload-test",
        "company.txt",
        req_ids,
        "测试企业",
        "XH-YB-V3.2",
        processing_warnings=warnings,
    )

    assert engine == "deterministic_text_parser"
    assert len(facts) == 1
    assert facts[0].raw_excerpt in raw_text
    assert facts[0].is_synthetic is False
    assert any("前 30 个条款编号" in w for w in warnings)
    assert any("前 4000 字" in w for w in warnings)
    assert any("未通过原文短摘校验" in w for w in warnings)



def test_llm_declined_draft_is_never_used_as_bid_response(tmp_path: Path):
    """Live 15B eval: the model sometimes refuses ("无法基于…生成") — that text must not become a SUPPORTED response."""
    assert is_llm_declined_draft("【事实不足】缺少该功能的截图证明")
    assert is_llm_declined_draft("无法基于提供的企业事实生成该项响应。")
    assert is_llm_declined_draft("抱歉，无法确认所投产品具备该功能")
    assert is_llm_declined_draft("我无法按该要求起草。招标要求免费维护36个月，企业事实仅支持24个月。")
    assert is_llm_declined_draft("很抱歉，现有事实无法支撑本项")
    assert is_llm_declined_draft("根据现有企业事实，无法起草该项响应。")
    assert is_llm_declined_draft("现有企业事实不足以支撑本项响应。")
    assert is_llm_declined_draft("我无法基于现有企业事实起草该响应草稿。现有事实仅说明…")
    assert is_llm_declined_draft("我无法按该要求起草。招标要求免费维护36个月。")
    # prohibition-style requirements are answered with a leading negation; those are real responses
    assert not is_llm_declined_draft("所投 XH-YB-V3.2 支持门诊费用统计，无法登录用户自动锁定。")
    assert not is_llm_declined_draft("不能对已结算单据进行二次修改，所投XH-YB-V3.2通过权限锁定实现。")
    assert not is_llm_declined_draft("无法为未授权用户导出数据，所投XH-YB-V3.2支持按角色控制。")
    assert not is_llm_declined_draft("未授权用户无法生成报表，所投XH-YB-V3.2按角色分配报表权限。")
    # an honest gap later in a real response stays a response
    assert not is_llm_declined_draft("所投XH-YB-V3.2支持门诊统计（白皮书第4页）。现有资料不足以证明柱形图展示，需补充截图。")

    orch = BidAgentOrchestrator(store=ProjectStore(db_path=tmp_path / "declined.sqlite3"))
    state = orch.create_project(scope_mode="hn_core_demo")
    row = next(r for r in state.rows if r.status == RowStatus.SUPPORTED)
    req = state.requirements[row.req_id]
    matched = match_facts_for_requirement(req, state.facts)
    refusal = "【事实不足】企业事实仅说明已通过内部功能验证，缺少该功能的具体参数证明。"

    evaluated = evaluate_row(state, row, req, matched, llm_draft=refusal, llm_model_name="minicpm_local_test")
    assert evaluated.status == RowStatus.NEEDS_REVIEW
    assert any(i.code == "LLM_DECLINED_INSUFFICIENT_FACTS" for i in evaluated.issues)
    assert "事实不足" not in (evaluated.user_response or "")
    assert "事实不足" not in (evaluated.model_draft or "")
    assert evaluated.deviation != "无偏差"
    assert evaluated.last_updated_by_model == "minicpm_local_test"


def test_model_drift_guard_ignores_identifiers_quoted_from_evidence(tmp_path: Path):
    orch = BidAgentOrchestrator(store=ProjectStore(db_path=tmp_path / "drift.sqlite3"))
    state = orch.create_project(scope_mode="hn_core_demo")
    row = next(r for r in state.rows if r.status == RowStatus.SUPPORTED)
    req = state.requirements[row.req_id]
    matched = match_facts_for_requirement(req, state.facts)
    model = next(f.product_model for f in matched if f.product_model)
    prefix = model.split("-")[0]
    report_no = f"{prefix}-2025-001"
    matched = [matched[0].model_copy(update={"raw_excerpt": matched[0].raw_excerpt + f"（检测报告编号 {report_no}）"})] + matched[1:]

    quoted = evaluate_row(
        state, row, req, matched, llm_draft=f"所投 {model} 满足本项要求，见检测报告 {report_no}。", llm_model_name="minicpm_local_test"
    )
    assert not any(i.code == "DRAFT_MODEL_DRIFT" for i in quoted.issues)

    drifted = evaluate_row(
        state, row, req, matched, llm_draft=f"所投 {prefix}-YB-V9.9 满足本项要求。", llm_model_name="minicpm_local_test"
    )
    assert any(i.code == "DRAFT_MODEL_DRIFT" for i in drifted.issues)

    # a truncated model is still drift even though it is a substring of the real one in the evidence
    if "." in model:
        truncated = model.rsplit(".", 1)[0]
        cut = evaluate_row(state, row, req, matched, llm_draft=f"所投 {truncated} 版本满足本项要求。", llm_model_name="minicpm_local_test")
        assert any(i.code == "DRAFT_MODEL_DRIFT" for i in cut.issues)
    # a sentence-final ASCII period is not part of the model token
    period = evaluate_row(state, row, req, matched, llm_draft=f"所投产品为 {model}.", llm_model_name="minicpm_local_test")
    assert not any(i.code == "DRAFT_MODEL_DRIFT" for i in period.issues)


def test_fact_extraction_uses_json_schema_and_degrades_on_http_400(monkeypatch):
    import io
    import urllib.error

    from bid_agent import model_gateway as mg

    sent: list[dict] = []
    raw_text = "针对条款 HN-T001：所投 XH-YB-V3.2 支持门诊费用统计并附白皮书。"
    facts_payload = {"facts": [{"target_req_ids": ["HN-T001"], "summary": "门诊费用统计", "raw_excerpt": "所投 XH-YB-V3.2 支持门诊费用统计"}]}

    class _Resp:
        def __init__(self, body: dict):
            self._b = json.dumps(body, ensure_ascii=False).encode()

        def read(self):
            return self._b

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=None):
        body = json.loads(req.data.decode())
        sent.append(body)
        if body["response_format"]["type"] == "json_schema":
            raise urllib.error.HTTPError(req.full_url, 400, "schema unsupported", {}, io.BytesIO(b""))
        return _Resp({"model": "m", "choices": [{"message": {"content": json.dumps(facts_payload, ensure_ascii=False)}}]})

    monkeypatch.setattr(mg.urllib.request, "urlopen", fake_urlopen)
    gw = LocalMiniCPMGateway()
    monkeypatch.setattr(gw, "health_status", lambda: {"llm": {"online": True}})
    facts, engine = gw.extract_facts_from_free_text(raw_text, "doc-x", "company.txt", ["HN-T001"], "测试企业", "XH-YB-V3.2")

    assert sent[0]["response_format"]["type"] == "json_schema"
    assert sent[0]["response_format"]["json_schema"]["schema"]["required"] == ["facts"]
    assert sent[1]["response_format"] == {"type": "json_object"}
    assert engine.startswith("minicpm_local")
    assert len(facts) == 1 and facts[0].target_req_ids == ["HN-T001"]
