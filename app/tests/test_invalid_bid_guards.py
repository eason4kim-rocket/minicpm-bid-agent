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

from bid_agent.models import CompanyFact  # noqa: E402
from bid_agent.proofs import model_tokens, provides, required_proofs  # noqa: E402

_STAR_REPORT = "1、★所投设备须提供权威第三方检测机构出具的整机防护等级检测报告，防护等级不低于IP65。"


def test_required_proofs_reads_what_the_clause_asks_for():
    assert required_proofs(_STAR_REPORT) == ["test_report"]
    assert required_proofs("★试验证书须提供原件扫描件") == ["test_report", "certificate"]
    assert required_proofs("投标人须具备有效的医疗器械经营许可证") == ["certificate"]
    assert required_proofs("应提供绿色施工承诺函，格式自拟") == ["commitment"]
    assert required_proofs("提供软件功能截图并加盖投标人公章") == ["screenshot"]
    assert required_proofs("须提供产品彩页等相关证明材料") == ["proof"]
    # Forms joined by "或者" are alternatives: any proof will do, not only the last one named.
    assert required_proofs("须提供产品彩页或者产品白皮书或者制造商网页(提供查询网址)截图等相关证明材料") == ["proof"]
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


def test_waived_or_promised_proofs_are_not_asked_for():
    assert required_proofs("不需要提供检测报告") == []
    assert required_proofs("可不提供检测报告") == []
    assert required_proofs("本项目不提供检测报告，由采购人送检") == []
    # ...but "不提供…的，无效" states the consequence of a missing proof, so it is asked for.
    assert required_proofs("不提供检测报告的，按无效投标处理") == ["test_report"]
    # A service promise is not a commitment letter; "提供承诺函/出具书面承诺" is.
    assert required_proofs("提供7×24驻场服务，并承诺2小时到场") == []
    assert required_proofs("须出具书面承诺，保证原厂正品") == ["commitment"]
    assert required_proofs("投标人应提供绿色施工承诺。") == ["commitment"]  # IB-040
    assert required_proofs("提供设备并承诺按期交货") == []
    assert required_proofs("须提供原厂商出具的售后服务承诺原件") == ["commitment"]  # T02
    assert required_proofs("如提供虚假承诺的，按相关规定处理") == []  # T01
    # The ask runs past a comma, unless the next segment is about the purchaser.
    assert required_proofs("提供设备安装调试，检测报告由采购人自行委托") == []
    assert required_proofs("应提供详细的售后服务方案,包含《售后服务承诺书》,承诺") == ["commitment"]  # H08


def test_unaltered_report_is_present_and_interfaces_are_not_models():
    fact = CompanyFact(fact_id="F", doc_id="D", doc_name="d.txt", raw_excerpt="已提供未经涂改的检测报告原件扫描件")
    assert provides(fact, "test_report")
    assert model_tokens("支持Wi-Fi、USB-C、Type-C、RJ-45、RS-485接口，型号XH-YB-V3.2") == {"XH-YB-V3.2"}


def test_interfaces_and_file_names_do_not_make_a_mismatch(tmp_path: Path):
    orch, state, row = _upload_with_company(
        tmp_path, _STAR_REPORT, "UP-R001 已提供XH-YB-V3.2整机防护等级检测报告，防护等级IP65，见第12页。"
    )
    assert not _codes(row) & {"MISSING_PROOF_DOC", "PROOF_WITHOUT_MODEL", "PRODUCT_MODEL_MISMATCH"}
    # A spec page that names no model, only interfaces, in a hyphenated file.
    orch.apply_supplement(
        state.project_id, filename="spec-v2.txt", raw_content="UP-R001 设备接口：Wi-Fi、USB-C、Type-C、RJ-45。"
    )
    state = orch.store.load(state.project_id)
    assert "PRODUCT_MODEL_MISMATCH" not in _codes(_row(state, row.row_id))


def test_correct_report_uploaded_later_clears_the_mismatch(tmp_path: Path):
    orch, state, row = _upload_with_company(
        tmp_path, _STAR_REPORT, "UP-R001 已提供XH-YB-V2.0整机防护等级检测报告，防护等级IP65，见第12页。"
    )
    assert "PRODUCT_MODEL_MISMATCH" in _codes(row)
    # A later note naming the bid model but no report does not replace the old-model report.
    orch.apply_supplement(state.project_id, filename="说明.txt", raw_content="UP-R001 本项目所投型号为XH-YB-V3.2。")
    state = orch.store.load(state.project_id)
    assert "PRODUCT_MODEL_MISMATCH" in _codes(_row(state, row.row_id))
    orch.apply_supplement(
        state.project_id,
        filename="新检测报告.txt",
        raw_content="UP-R001 已提供XH-YB-V3.2整机防护等级检测报告，防护等级IP65，见第3页。",
    )
    state = orch.store.load(state.project_id)
    fixed = _row(state, row.row_id)
    assert not _codes(fixed) & {"MISSING_PROOF_DOC", "PROOF_WITHOUT_MODEL", "PRODUCT_MODEL_MISMATCH"}
    state = orch.update_row(state.project_id, row.row_id, deviation="无偏离")
    orch.confirm_row(state.project_id, row.row_id, actor="复核员", review_note="核对新报告第3页型号")


def test_model_given_as_a_field_counts_as_named(tmp_path: Path):
    import json

    orch, state, row = _upload_with_company(
        tmp_path, _STAR_REPORT, "UP-R001 已提供整机防护等级检测报告，防护等级IP65，见第12页。"
    )
    assert "PROOF_WITHOUT_MODEL" in _codes(row)
    package = {
        "facts": [
            {
                "target_req_ids": ["UP-R001"],
                "product_model": "XH-YB-V3.2",
                "summary": "整机防护等级检测报告，防护等级IP65",
                "raw_excerpt": "整机防护等级检测报告，防护等级IP65，见第12页",
            }
        ]
    }
    orch.apply_supplement(
        state.project_id, filename="报告.json", raw_content=json.dumps(package, ensure_ascii=False)
    )
    state = orch.store.load(state.project_id)
    assert "PROOF_WITHOUT_MODEL" not in _codes(_row(state, row.row_id))


def test_track_record_proof_needs_no_product_model(tmp_path: Path):
    orch, state, row = _upload_with_company(
        tmp_path,
        "1、投标人须提供近三年类似项目业绩合同等证明材料。",
        "UP-R001 已提供近三年类似项目业绩合同3份，见第30-45页。",
    )
    assert not _codes(row) & {"MISSING_PROOF_DOC", "PROOF_WITHOUT_MODEL", "PRODUCT_MODEL_MISMATCH"}


def test_unnumbered_short_tender_still_lists_the_proofs(tmp_path: Path):
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    # Too short for a clause (<18 chars) and unnumbered, so only the short-document fallback picks it up.
    for i, line in enumerate(["本页为采购需求补充说明附页", "附第三方机构的检测报告原件一份", "所投整机质保期应不少于五年"]):
        page.insert_text((75, 100 + 200 * i), line, fontname="china-s", fontsize=10)
    pdf = tmp_path / "t.pdf"
    doc.save(pdf)
    orch = BidAgentOrchestrator(store=ProjectStore(db_path=tmp_path / "db.sqlite3"), upload_root=tmp_path / "up")
    state = orch.create_project_from_upload(
        tender_filename="t.pdf", tender_bytes=pdf.read_bytes(), use_llm=False, use_ocr=False
    )
    reqs = list(state.requirements.values())
    assert reqs and all(r.category == "待确认条目" for r in reqs)
    assert {tuple(r.required_materials) for r in reqs} == {(), ("test_report",)}
    assert [r.numeric_spec["value"] for r in reqs if r.numeric_spec] == [5]


# --- Warranty periods written in years (IB-058: ★质保期自验收合格之日起低于五年) ---

from bid_agent.periods import fact_period, warranty_spec  # noqa: E402


def test_warranty_spec_reads_years_months_and_chinese_numerals():
    assert warranty_spec("★质保期：自验收合格之日起不少于五年。")["value"] == 5
    assert warranty_spec("★质保期：自验收合格之日起不少于五年。")["unit"] == "years"
    assert warranty_spec("所有货物保修期从最终验收合格之日起计算不少于三年(含三年)")["value"] == 3
    assert warranty_spec("整机质保≥12 个月")["unit"] == "months"
    assert warranty_spec("整机免费维护二十四个月")["value"] == 24
    # A scoring step, a period after the warranty and a date are not the warranty asked for.
    assert warranty_spec("延长质保期每增加1年得1分") is None
    assert warranty_spec("质保期满后3年内提供备件") is None
    assert warranty_spec("质保期从2024年起计算") is None
    assert warranty_spec("每增加1年质保得1分") is None
    assert warranty_spec("质保期满后提供3年维护") is None
    # A deposit, an obligation during the warranty, and 运维保障 are not the warranty period either.
    assert warranty_spec("质保金在验收合格满1年后无息退还。") is None
    assert warranty_spec("质保期内，提供5年免费软件升级。") is None
    assert warranty_spec("质保期内提供5年免费软件升级") is None
    assert warranty_spec("运维保障期不少于3年") is None
    assert warranty_spec("提供3年质保")["value"] == 3
    multi = warranty_spec("整机质保期不少于1年，核心部件质保期不少于5年。")
    assert (multi["value"], multi.get("min_value")) == (5, 1)


def test_fact_period_ignores_dates_and_prefers_the_warranty():
    # "2023年" used to be read as a 23-year warranty, which passes any years threshold.
    assert fact_period("公司成立于2023年，所投设备质保3年。") == (3.0, "years")
    assert fact_period("近3年业绩良好，整机保修5年。") == (5.0, "years")
    assert fact_period("公司成立于2019年。") is None
    assert fact_period("我公司成立十年，提供整机保修服务。") is None
    assert fact_period("在满足36个月基础维护前提下，承诺提供6年免费质保服务") == (36.0, "months")
    assert fact_period("提供36个月原厂服务") == (36.0, "months")


def test_star_warranty_in_years_below_the_threshold_is_a_mismatch(tmp_path: Path):
    clause = "1、★设备整机质保期自验收合格之日起不少于五年。"
    orch, state, row = _upload_with_company(
        tmp_path, clause, "UP-R001 公司成立于2023年，所投设备XH-YB-V3.2整机质保期为3年，自验收合格之日起计算。"
    )
    assert row.matched_fact_ids
    assert "NUMERIC_THRESHOLD_MISMATCH" in _codes(row)
    message = next(i.message for i in row.issues if i.code == "NUMERIC_THRESHOLD_MISMATCH")
    assert "要求≥5年" in message and "3年" in message and "years" not in message
    state = orch.update_row(state.project_id, row.row_id, deviation="无偏离")
    with pytest.raises(ValueError, match="参数不符"):
        orch.confirm_row(state.project_id, row.row_id, actor="复核员", review_note="已核对")
    # Declared honestly as 负偏离, the ★ clause still blocks the confirmed export.
    state = orch.update_row(state.project_id, row.row_id, user_response="质保3年", deviation="负偏离")
    state = orch.confirm_row(
        state.project_id, row.row_id, actor="复核员", allow_negative_deviation=True, review_note="如实申报"
    )
    assert compute_export_preflight(state)["can_export_confirmed"] is False

    (tmp_path / "ok").mkdir()
    (tmp_path / "months").mkdir()
    orch2, state2, row2 = _upload_with_company(
        tmp_path / "ok", clause, "UP-R001 所投设备XH-YB-V3.2整机质保期为五年，自验收合格之日起计算。"
    )
    assert not _codes(row2) & {"NUMERIC_THRESHOLD_MISMATCH", "NUMERIC_VALUE_MISSING"}

    orch3, state3, row3 = _upload_with_company(
        tmp_path / "months", clause, "UP-R001 所投设备XH-YB-V3.2整机质保60个月，自验收合格之日起计算。"
    )
    assert not _codes(row3) & {"NUMERIC_THRESHOLD_MISMATCH", "NUMERIC_VALUE_MISSING"}


def test_a_bare_company_age_is_no_warranty_period(tmp_path: Path):
    _, _, row = _upload_with_company(
        tmp_path,
        "1、★设备整机质保期自验收合格之日起不少于五年。",
        "UP-R001 我公司成立十年，所投XH-YB-V3.2提供整机保修服务。",
    )
    assert "NUMERIC_VALUE_MISSING" in _codes(row)


def test_a_later_commitment_letter_does_not_hide_the_stated_period(tmp_path: Path):
    orch, state, row = _upload_with_company(
        tmp_path,
        "1、★设备整机质保期自验收合格之日起不少于五年，并提供质保承诺函。",
        "UP-R001 所投XH-YB-V3.2整机质保5年。",
    )
    orch.apply_supplement(state.project_id, filename="补件.txt", raw_content="UP-R001 已提供XH-YB-V3.2质保承诺函，见第3页。")
    row = _row(orch.store.load(state.project_id), row.row_id)
    assert not {c for c in _codes(row) if c.startswith("NUMERIC")}


def test_several_warranty_periods_need_a_person_not_a_false_mismatch(tmp_path: Path):
    clause = "1、核心部件质保期不少于5年，整机质保期自验收合格之日起不少于1年。"
    orch, state, row = _upload_with_company(
        tmp_path, clause, "UP-R001 所投XH-YB-V3.2整机质保1年，核心部件质保5年。"
    )
    assert "NUMERIC_NEEDS_REVIEW" in _codes(row)
    assert "NUMERIC_THRESHOLD_MISMATCH" not in _codes(row)
    state = orch.update_row(state.project_id, row.row_id, deviation="无偏离")
    with pytest.raises(ValueError, match="复核备注"):
        orch.confirm_row(state.project_id, row.row_id, actor="复核员", review_note="")

    (tmp_path / "low").mkdir()
    _, _, low = _upload_with_company(
        tmp_path / "low", clause, "UP-R001 所投XH-YB-V3.2整机质保6个月，核心部件质保6个月。"
    )
    assert "NUMERIC_THRESHOLD_MISMATCH" in _codes(low)


def test_triangle_rule_sentence_tells_substantive_from_scoring_marks():
    from bid_agent.ingestion import triangle_rule_sentence

    # Wording from T01 / T02 / T11 and IB-065: a ▲ 负偏离 voids the bid.
    for text in [
        "第一部分：技术要求标注“▲”号条款为实质性内容要求，必须满足，否则视为竞标无效处理。",
        "本项目凡标注“▲”的条款或要求不响应或不满足的，投标文件即作无效投标处理。",
        "2.“实质性要求”是指招标文件中已经指明不满足则投标无效的条款，或者采购需求中带“▲”的条款。",
        "4.“技术参数”中带“▲”符号的为实质性技术参数，不提供或如为负偏离按无效投标处理。",
        "25.8评审委员会评定有实质上“▲”条款的负偏离的。",
    ]:
        assert triangle_rule_sentence(text), text
    # Wording from H02 / H07 / H08 / T03 / T01: ▲ is a scoring mark, or the 无效 is about something else.
    for text in [
        "技术要求中标注“★”条款为实质性要求条款，负偏离或未响应的，作无效标处理；技术要求中标注“▲”条款为关键技术参数，负偏离或未响应的扣4分。",
        "加“▲”号的技术条款为重要技术指标，每一项负偏离扣1分。",
        "标注“★”的为实质性指标，必须满足，否则按无效投标处理；负偏离扣分项：标注“▲”的为重要指标。",
        "②标注“★”的条款为本项目实质性要求，不作为本项评审③标注“▲”的技术参数需提供检验检测报告佐证。",
        "▲进口产品说明本项目中所有产品不接受进口产品参与竞标，如有此类产品参与竞标的做无效竞标处理。",
        "▲3、测量范围：0至400kPa，否则无效。",
    ]:
        assert triangle_rule_sentence(text) is None, text


def _triangle_row_after_negative(tmp_path: Path, rule: str):
    orch, state = _upload(
        tmp_path,
        [rule, "1、供应商应提供设备安装调试及操作培训服务。", "2、▲测量范围：0至400kPa，分辨率不低于0.1kPa。"],
    )
    (tri,) = [r for r in state.rows if r.is_triangle]
    state = orch.update_row(state.project_id, tri.row_id, user_response="所投产品量程为0至300kPa", deviation="负偏离")
    state = orch.confirm_row(
        state.project_id, tri.row_id, actor="复核员", allow_negative_deviation=True, review_note="如实申报"
    )
    return state, tri


def test_triangle_negative_blocks_export_when_the_tender_makes_triangle_substantive(tmp_path: Path):
    # IB-065: "评审委员会评定有实质上“▲”条款的负偏离的" voids the bid in that tender.
    state, tri = _triangle_row_after_negative(
        tmp_path, "说明：本项目凡标注“▲”的条款不满足的，投标文件即作无效投标处理。"
    )
    assert tri.is_mandatory
    pf = compute_export_preflight(state)
    assert tri.req_id in pf["mandatory_negative"]
    assert pf["can_export_confirmed"] is False
    assert any("▲条款为实质性要求" in s.summary for s in state.agent_steps)


def test_triangle_negative_only_costs_points_when_triangle_is_a_scoring_mark(tmp_path: Path):
    state, tri = _triangle_row_after_negative(tmp_path, "说明：加“▲”号的技术条款为重要技术指标，每一项负偏离扣1分。")
    assert not tri.is_mandatory
    assert tri.req_id not in compute_export_preflight(state)["mandatory_negative"]
    assert not any("▲条款为实质性要求" in s.summary for s in state.agent_steps)


def test_triangle_rule_in_the_instructions_applies_to_a_chosen_technical_page_range(tmp_path: Path):
    # The 投标须知 page declaring ▲ substantive is usually outside the pages the user picks.
    doc = fitz.open()
    doc.new_page(width=595, height=842).insert_text(
        (75, 100), "2.“实质性要求”是指不能负偏离的条款，或者采购需求中带“▲”的条款。", fontname="china-s", fontsize=10
    )
    page = doc.new_page(width=595, height=842)
    for i, text in enumerate(["1、供应商应提供设备安装调试及操作培训服务。", "2、▲测量范围：0至400kPa，分辨率不低于0.1kPa。"]):
        page.insert_text((75, 100 + 30 * i), text, fontname="china-s", fontsize=10)
    pdf = tmp_path / "t.pdf"
    doc.save(pdf)
    orch = BidAgentOrchestrator(store=ProjectStore(db_path=tmp_path / "db.sqlite3"), upload_root=tmp_path / "up")
    state = orch.create_project_from_upload(
        tender_filename="t.pdf", tender_bytes=pdf.read_bytes(), page_range="2", use_llm=False, use_ocr=False
    )
    (tri,) = [r for r in state.rows if r.is_triangle]
    assert tri.is_mandatory
    assert any("第1页（不在选定页码内）规定▲条款为实质性要求" in s.summary for s in state.agent_steps)


def test_one_triangle_clause_with_its_own_invalidity_is_no_rule_for_every_triangle():
    from bid_agent.ingestion import triangle_rule_sentence

    # Review: a single ▲ clause, a negated definition, and "不作为有效投标" wording.
    assert triangle_rule_sentence("▲项目负责人须具有一级建造师证书，否则投标无效。") is None
    assert triangle_rule_sentence("▲参数测量范围0至400kPa，不满足按无效投标处理。") is None
    assert triangle_rule_sentence("“实质性要求”是指已经指明不满足则投标无效的条款，不包括带“▲”的条款。") is None
    assert triangle_rule_sentence("本项目非实质性▲条款允许负偏离。") is None
    assert triangle_rule_sentence("标注▲的条款为实质性条款，不满足的不作为有效投标。")


def _tender_pages(tmp_path: Path, pages: list[list[str]]) -> Path:
    doc = fitz.open()
    for lines in pages:
        page = doc.new_page(width=595, height=842)
        for i, text in enumerate(lines):
            page.insert_text((75, 100 + 30 * i), text, fontname="china-s", fontsize=10)
    pdf = tmp_path / "t.pdf"
    doc.save(pdf)
    return pdf


def test_a_tender_that_also_scores_triangle_negatives_is_flagged_not_upgraded(tmp_path: Path):
    pdf = _tender_pages(
        tmp_path,
        [
            ["2.“实质性要求”是指不能负偏离的条款，或者采购需求中带“▲”的条款。"],
            ["技术评分：标注“▲”的技术参数每有一项负偏离扣1分。"],
            ["1、供应商应提供设备安装调试及操作培训服务。", "2、▲测量范围：0至400kPa，分辨率不低于0.1kPa。"],
        ],
    )
    orch = BidAgentOrchestrator(store=ProjectStore(db_path=tmp_path / "db.sqlite3"), upload_root=tmp_path / "up")
    state = orch.create_project_from_upload(
        tender_filename="t.pdf", tender_bytes=pdf.read_bytes(), page_range="3", use_llm=False, use_ocr=False
    )
    (tri,) = [r for r in state.rows if r.is_triangle]
    assert not tri.is_mandatory
    step = next(s for s in state.agent_steps if s.action == "triangle_rule_conflict")
    assert step.status == "waiting_user" and "第2页" in step.summary
