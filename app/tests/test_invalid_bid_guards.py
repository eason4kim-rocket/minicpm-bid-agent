"""Guards derived from real 2025–2026 invalid-bid (废标) reasons, see research/invalid_bid_reasons."""

from __future__ import annotations

import sys
from pathlib import Path

import fitz
import pytest

APP_SRC = Path(__file__).resolve().parents[1] / "src"
if str(APP_SRC) not in sys.path:
    sys.path.insert(0, str(APP_SRC))

from bid_agent.agent import BidAgentOrchestrator
from bid_agent.exporters import compute_export_preflight, export_project_bundle
from bid_agent.storage import ProjectStore


def _upload(tmp_path: Path, lines: list[str]):
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    for i, text in enumerate(lines):
        page.insert_text((75, 100 + 30 * i), text, fontname="china-s", fontsize=10)
    pdf = tmp_path / "t.pdf"
    doc.save(pdf)
    orch = BidAgentOrchestrator(store=ProjectStore(db_path=tmp_path / "db.sqlite3"), upload_root=tmp_path / "up")
    state = orch.create_project_from_upload(
        tender_filename="t.pdf", tender_bytes=pdf.read_bytes(), use_llm=False, use_ocr=False
    )
    return orch, state


def _declare_negative_and_confirm_all(orch: BidAgentOrchestrator, state):
    for row in list(state.rows):
        state = orch.update_row(
            state.project_id, row.row_id, user_response="所投产品暂不满足该项要求", deviation="负偏离"
        )
        state = orch.confirm_row(
            state.project_id,
            row.row_id,
            actor="复核员",
            allow_negative_deviation=True,
            review_note="核实后如实申报负偏离",
        )
    return state


def test_star_clause_declared_negative_blocks_confirmed_export(tmp_path: Path):
    # IB-001 / IB-006 / IB-009: a ★ clause answered with 负偏离 voids the bid at 符合性审查.
    orch, state = _upload(
        tmp_path,
        [
            "1、供应商应提供设备安装调试及操作培训服务。",
            "2、★设备整机质保期不少于36个月，自验收合格之日起计算。",
        ],
    )
    star = [r for r in state.rows if r.is_mandatory]
    assert len(star) == 1 and len(state.rows) == 2

    state = _declare_negative_and_confirm_all(orch, state)
    assert all(r.status.value == "confirmed" for r in state.rows)

    pf = compute_export_preflight(state)
    assert pf["mandatory_negative"] == [star[0].req_id]
    assert pf["can_export_confirmed"] is False
    assert any("无效投标" in w for w in pf["warnings"])

    triage = orch.compute_gap_triage(state)
    assert triage["can_export_confirmed"] is False
    assert any(a["type"] == "mandatory_negative_deviation" for a in triage["next_actions"])
    # Only the ★ negative deviation blocks now: the headline must not send the user off to 补件.
    assert "将被判无效投标" in triage["headline"] and "补件无法解除" in triage["headline"]
    assert triage["blocking_row_ids"] == [star[0].row_id]

    with pytest.raises(ValueError, match="负偏离"):
        export_project_bundle(state, mode="confirmed", export_root=tmp_path / "exp")
    export_project_bundle(state, mode="draft", export_root=tmp_path / "exp")  # an honest draft still exports


def test_negative_deviation_on_ordinary_clause_does_not_block(tmp_path: Path):
    orch, state = _upload(tmp_path, ["1、供应商应提供设备安装调试及操作培训服务。"])
    state = _declare_negative_and_confirm_all(orch, state)
    pf = compute_export_preflight(state)
    assert pf["mandatory_negative"] == []
    assert pf["can_export_confirmed"] is True


def test_unanswered_star_clause_cannot_be_confirmed_or_exported(tmp_path: Path):
    # IB-015 / IB-047 / IB-050 / IB-073 / IB-081 / IB-091: a ★ clause left unanswered (偏离情况未应答).
    orch, state = _upload(tmp_path, ["1、★供应商须提供7×24小时驻场运维服务。"])
    (row,) = state.rows
    assert row.is_mandatory and not row.user_response
    assert row.deviation == "待补充"  # never auto-filled as 无偏差 without company evidence
    with pytest.raises(ValueError):
        orch.confirm_row(state.project_id, row.row_id, actor="复核员", review_note="x")
    pf = compute_export_preflight(state)
    assert pf["can_export_confirmed"] is False
    with pytest.raises(ValueError):
        export_project_bundle(state, mode="confirmed", export_root=tmp_path / "exp")


def test_star_negative_shows_in_triage_before_it_is_confirmed(tmp_path: Path):
    # The warning must appear as soon as the deviation is set, not only after confirmation, and a row
    # that is both 缺材料 and ★负偏离 is one blocking row, not two.
    orch, state = _upload(tmp_path, ["1、★设备整机质保期不少于36个月，自验收合格之日起计算。"])
    (row,) = state.rows
    state = orch.update_row(state.project_id, row.row_id, user_response="暂不满足", deviation="负偏离")
    triage = orch.compute_gap_triage(state)
    action = next(a for a in triage["next_actions"] if a["type"] == "mandatory_negative_deviation")
    assert action["rows"] == [row.req_id]
    assert triage["blocking_row_ids"] == [row.row_id]
    assert triage["blocking_count"] == 1
    assert compute_export_preflight(state)["mandatory_negative"] == [row.req_id]


def test_pending_deviation_blocks_confirmation(tmp_path: Path):
    # A row with evidence but a deviation still "待补充" (偏离情况未应答) cannot be confirmed.
    from bid_agent.models import RowStatus

    orch = BidAgentOrchestrator(store=ProjectStore(db_path=tmp_path / "db.sqlite3"))
    state = orch.create_project(scope_mode="hn_core_demo")
    row = next(r for r in state.rows if r.status == RowStatus.SUPPORTED)
    state = orch.update_row(state.project_id, row.row_id, deviation="待补充")
    row = next(r for r in state.rows if r.row_id == row.row_id)
    assert row.deviation == "待补充"
    with pytest.raises(ValueError, match="待补充"):
        orch.confirm_row(state.project_id, row.row_id, actor="复核员", review_note="已核对")


# --- Proof documents and the model printed on them (IB-004/005/011/068/078/012/071/040/049/075/008/053/087/088) ---

from bid_agent.proofs import model_tokens, required_proofs  # noqa: E402

_STAR_REPORT = "1、★所投设备须提供权威第三方检测机构出具的整机防护等级检测报告，防护等级不低于IP65。"


def test_required_proofs_reads_what_the_clause_asks_for():
    assert required_proofs(_STAR_REPORT) == ["test_report"]
    assert required_proofs("★试验证书须提供原件扫描件") == ["test_report", "certificate"]
    assert required_proofs("投标人须具备有效的医疗器械经营许可证") == ["certificate"]
    assert required_proofs("应提供绿色施工承诺函，格式自拟") == ["commitment"]
    assert required_proofs("提供软件功能截图并加盖投标人公章") == ["screenshot"]
    assert required_proofs("须提供产品彩页等相关证明材料") == ["proof"]
    # A service promise is not a document to attach, and a waived proof is not asked for.
    assert required_proofs("供应商承诺7×24小时响应，2小时内到场") == []
    assert required_proofs("本项目无需提供检测报告") == []
    assert required_proofs("检测报告无需提供，中标后核验") == []


def test_model_tokens_skip_standards_years_clause_ids_and_tender_text():
    text = "XH-YB-V2.0 检测报告，依据GB-4208、ISO-9001，CNAS-L1234，No-2024001，UP-R001，样例型号AB-100"
    assert model_tokens(text, ignore="参考型号AB-100或同等") == {"XH-YB-V2.0"}


def _upload_with_company(tmp_path: Path, clause: str, company: str, model: str = "XH-YB-V3.2"):
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((75, 100), clause, fontname="china-s", fontsize=10)
    pdf = tmp_path / "t.pdf"
    doc.save(pdf)
    orch = BidAgentOrchestrator(store=ProjectStore(db_path=tmp_path / "db.sqlite3"), upload_root=tmp_path / "up")
    state = orch.create_project_from_upload(
        tender_filename="t.pdf",
        tender_bytes=pdf.read_bytes(),
        company_files=[("响应资料.txt", company.encode("utf-8"))],
        product_model=model,
        use_llm=False,
        use_ocr=False,
    )
    (row,) = state.rows
    return orch, state, row


def _codes(row) -> set[str]:
    return {i.code for i in row.issues}


def _row(state, row_id):
    return next(r for r in state.rows if r.row_id == row_id)


def test_missing_test_report_blocks_confirmation_until_supplied(tmp_path: Path):
    # IB-004 / IB-005 / IB-011 / IB-068: the clause asked for a 检测报告 the bid did not attach.
    orch, state, row = _upload_with_company(
        tmp_path, _STAR_REPORT, "UP-R001 所投设备XH-YB-V3.2整机防护等级为IP65，满足招标要求。"
    )
    assert row.matched_fact_ids, "the company paragraph must be matched, so only the proof is missing"
    assert "MISSING_PROOF_DOC" in _codes(row)
    assert "检测/检验报告" in next(i.message for i in row.issues if i.code == "MISSING_PROOF_DOC")
    with pytest.raises(ValueError, match="缺材料"):
        orch.confirm_row(state.project_id, row.row_id, actor="复核员", review_note="已核对")
    assert compute_export_preflight(state)["can_export_confirmed"] is False

    # "未提供检测报告" names the report but says it is absent.
    orch.apply_supplement(
        state.project_id, filename="说明.txt", raw_content="UP-R001 XH-YB-V3.2 防护等级检测报告暂未提供，后补。"
    )
    state = orch.store.load(state.project_id)
    assert "MISSING_PROOF_DOC" in _codes(_row(state, row.row_id))

    orch.apply_supplement(
        state.project_id,
        filename="检测报告.txt",
        raw_content="UP-R001 已提供XH-YB-V3.2整机防护等级检测报告（CNAS-L1234，报告编号No-2025123），见第12页。",
    )
    state = orch.store.load(state.project_id)
    fixed = _row(state, row.row_id)
    assert not _codes(fixed) & {"MISSING_PROOF_DOC", "PROOF_WITHOUT_MODEL", "PRODUCT_MODEL_MISMATCH"}
    state = orch.update_row(state.project_id, row.row_id, deviation="无偏离")
    orch.confirm_row(state.project_id, row.row_id, actor="复核员", review_note="核对报告第12页型号与等级")


def test_proof_for_another_model_is_a_mismatch(tmp_path: Path):
    # IB-088: 证明材料所载型号与投标型号不一致.
    orch, state, row = _upload_with_company(
        tmp_path, _STAR_REPORT, "UP-R001 已提供XH-YB-V2.0整机防护等级检测报告，防护等级IP65，见第12页。"
    )
    assert "PRODUCT_MODEL_MISMATCH" in _codes(row)
    assert "MISSING_PROOF_DOC" not in _codes(row)
    msg = next(i.message for i in row.issues if i.code == "PRODUCT_MODEL_MISMATCH")
    assert "XH-YB-V2.0" in msg and "XH-YB-V3.2" in msg
    with pytest.raises(ValueError):
        orch.confirm_row(state.project_id, row.row_id, actor="复核员", review_note="已核对")


def test_report_without_any_model_cannot_prove_the_clause(tmp_path: Path):
    # IB-087: 检测报告未体现产品型号. Standard and lab numbers are not models.
    orch, state, row = _upload_with_company(
        tmp_path,
        _STAR_REPORT,
        "UP-R001 已提供整机防护等级检测报告，依据GB-4208检测，CNAS-L1234，防护等级IP65，见第12页。",
    )
    assert "PROOF_WITHOUT_MODEL" in _codes(row)
    assert "PRODUCT_MODEL_MISMATCH" not in _codes(row)
    with pytest.raises(ValueError):
        orch.confirm_row(state.project_id, row.row_id, actor="复核员", review_note="已核对")


def test_missing_commitment_letter_blocks_even_on_ordinary_clause(tmp_path: Path):
    # IB-040 / IB-049 / IB-075: 未按要求提供承诺函. Declaring it honestly as 负偏离 stays possible.
    orch, state, row = _upload_with_company(
        tmp_path,
        "1、投标人应提供中标后使用全新原厂设备的承诺函，格式自拟并加盖公章。",
        "UP-R001 我公司中标后使用全新原厂设备，设备型号XH-YB-V3.2。",
    )
    assert not row.is_mandatory
    assert "MISSING_PROOF_DOC" in _codes(row)
    with pytest.raises(ValueError):
        orch.confirm_row(state.project_id, row.row_id, actor="复核员", review_note="已核对")
    state = _declare_negative_and_confirm_all(orch, state)
    assert compute_export_preflight(state)["can_export_confirmed"] is True


def test_no_model_check_when_the_bid_names_no_model(tmp_path: Path):
    # A service bid has no product model: a report without one is not a defect there.
    orch, state, row = _upload_with_company(
        tmp_path,
        "1、须提供第三方机构出具的等级保护测评检测报告。",
        "UP-R001 已提供第三方机构出具的等级保护测评检测报告，见第20页。",
        model="",
    )
    assert not _codes(row) & {"MISSING_PROOF_DOC", "PROOF_WITHOUT_MODEL", "PRODUCT_MODEL_MISMATCH"}
