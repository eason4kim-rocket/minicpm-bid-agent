"""End-to-end tests verifying roadmap M0–M4 acceptance criteria."""

from __future__ import annotations

from pathlib import Path
import sys

import pytest
from docx import Document
from fastapi.testclient import TestClient

APP_SRC = Path(__file__).resolve().parents[1] / "src"
if str(APP_SRC) not in sys.path:
    sys.path.insert(0, str(APP_SRC))

from bid_agent.agent import BidAgentOrchestrator
from bid_agent.exporters import compute_export_preflight, export_project_bundle
from bid_agent.models import RowStatus, SourceStatus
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
            orch.confirm_row(state.project_id, r.row_id, actor="张工")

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

