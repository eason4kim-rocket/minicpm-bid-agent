"""MiniCPM judges model and figure with a quoted sentence; the rules verify the quote and re-compute."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import fitz

APP_SRC = Path(__file__).resolve().parents[1] / "src"
if str(APP_SRC) not in sys.path:
    sys.path.insert(0, str(APP_SRC))

from bid_agent.agent import BidAgentOrchestrator  # noqa: E402
from bid_agent.judge import check_judgement, compute_figure, judgement_key, parse_threshold, values_in  # noqa: E402
from bid_agent.model_gateway import LocalMiniCPMGateway  # noqa: E402
from bid_agent.models import CompanyFact, RequirementItem  # noqa: E402
from bid_agent.rules import evaluate_row  # noqa: E402
from bid_agent.storage import ProjectStore  # noqa: E402

CLAUSE = "1、★投影机亮度不低于3600lm，须提供第三方检测报告。"
REPORT = "第三方检测报告：受检投影机型号XH-TY-V3.0，投影机亮度实测值为3450lm，检测结论合格。"


class FakeJudge(LocalMiniCPMGateway):
    """An online 15B that answers the judge prompt with a fixed reply (and declines to draft)."""

    def __init__(self, reply: dict):
        super().__init__()
        self.reply = reply
        self.calls = 0

    def health_status(self):
        return {"llm": {"online": True}, "ocr": {"online": False}}

    def chat_completion(self, system_prompt, user_prompt, max_tokens=600, **kw):
        if "证据核对员" not in system_prompt:
            return None, "fallback_after_error(test)"
        self.calls += 1
        return json.dumps(self.reply, ensure_ascii=False), "minicpm_local:fake-15b"


def _pdf(text: str, x: float = 75) -> bytes:
    doc = fitz.open()
    doc.new_page(width=595, height=842).insert_text((x, 100), text, fontname="china-s", fontsize=10)
    return doc.tobytes()


def _reply(**kw) -> dict:
    base = {
        "model_verdict": "match",
        "model_quote": "受检投影机型号XH-TY-V3.0",
        "value_verdict": "fails",
        "requirement_quote": "投影机亮度不低于3600lm",
        "value_quote": "亮度实测值为3450lm",
        "reason": "实测3450lm低于3600lm",
    }
    base.update(kw)
    return base


def _run(tmp_path: Path, reply: dict, report: str = REPORT, model: str = "XH-TY-V3.0"):
    gw = FakeJudge(reply)
    orch = BidAgentOrchestrator(
        store=ProjectStore(db_path=tmp_path / "db.sqlite3"), gateway=gw, upload_root=tmp_path / "up"
    )
    state = orch.create_project_from_upload(
        tender_filename="t.pdf",
        tender_bytes=_pdf(CLAUSE),
        company_files=[("检测报告.pdf", _pdf(report, 60))],
        product_model=model,
        use_ocr=False,
        use_llm=True,
    )
    (row,) = state.rows
    return orch, gw, state, row


def test_value_below_requirement_is_a_mismatch_with_the_quoted_sentence(tmp_path: Path):
    _, _, _, row = _run(tmp_path, _reply())
    issue = next(i for i in row.issues if i.code == "JUDGE_VALUE_FAILS")
    assert issue.category == "mismatch"
    assert "亮度实测值为3450lm" in issue.message and "3600lm" in issue.message and "第1页" in issue.message
    assert row.status.value == "mismatch"
    assert row.judgement_check["computed"] == {"op": ">=", "need": 3600, "have": 3450, "unit": "lm", "unit_label": "lm", "meets": False}
    assert row.judgement_check["value_fact_id"] in row.matched_fact_ids


def test_rules_overrule_a_judge_that_says_meets(tmp_path: Path):
    _, _, _, row = _run(tmp_path, _reply(value_verdict="meets"))
    assert "JUDGE_VALUE_FAILS" in {i.code for i in row.issues}


def test_judge_saying_fails_when_the_figure_meets_goes_to_a_person(tmp_path: Path):
    report = "第三方检测报告：受检投影机型号XH-TY-V3.0，投影机亮度实测值为3800lm，检测结论合格。"
    _, _, _, row = _run(tmp_path, _reply(value_quote="亮度实测值为3800lm"), report=report)
    codes = {i.code for i in row.issues}
    assert "JUDGE_NEEDS_REVIEW" in codes and "JUDGE_VALUE_FAILS" not in codes
    assert row.status.value == "needs_review"


def test_a_quote_not_in_the_source_is_not_believed(tmp_path: Path):
    _, _, _, row = _run(tmp_path, _reply(value_quote="亮度实测值为3000lm"))
    codes = {i.code for i in row.issues}
    assert "JUDGE_QUOTE_NOT_FOUND" in codes and "JUDGE_VALUE_FAILS" not in codes
    assert row.status.value == "needs_review"
    assert "value_fact_id" not in row.judgement_check


def test_a_meeting_figure_with_verified_quotes_adds_no_issue(tmp_path: Path):
    report = "第三方检测报告：受检投影机型号XH-TY-V3.0，投影机亮度实测值为3800lm，检测结论合格。"
    _, _, _, row = _run(tmp_path, _reply(value_verdict="meets", value_quote="亮度实测值为3800lm"), report=report)
    assert not [i for i in row.issues if i.code.startswith("JUDGE_")]
    assert row.judgement_check["computed"]["meets"] is True


def test_judgement_is_redone_when_the_bid_model_changes(tmp_path: Path):
    orch, gw, state, row = _run(tmp_path, _reply())
    assert gw.calls == 1
    old_key = row.evidence_judgement["key"]
    state = orch.set_product_model(state.project_id, "XH-TY-V3.1")
    assert gw.calls == 2
    assert state.rows[0].evidence_judgement["key"] != old_key
    # Unchanged evidence and model: the stored judgement is reused, not asked again.
    orch.set_product_model(state.project_id, "XH-TY-V3.1")
    assert gw.calls == 2


def test_a_stale_judgement_is_ignored():
    req = RequirementItem(req_id="R1", source_id="s", raw_text=CLAUSE, origin="uploaded_pdf")
    fact = CompanyFact(fact_id="F1", doc_id="d", doc_name="检测报告.pdf", actual_response_spec=REPORT, raw_excerpt=REPORT)
    judgement = {**_reply(), "key": judgement_key(req, [fact], "XH-TY-V3.0")}
    issues, _ = check_judgement(judgement, req, [fact], "XH-TY-V3.0", existing_codes=set())
    assert {i.code for i in issues} == {"JUDGE_VALUE_FAILS"}
    issues, checked = check_judgement(judgement, req, [fact], "XH-TY-V9.9", existing_codes=set())
    assert issues == [] and checked == {}


def test_model_mismatch_needs_another_model_in_the_quote():
    req = RequirementItem(req_id="R1", source_id="s", raw_text=CLAUSE, origin="uploaded_pdf")
    text = "检测报告：受检设备型号XH-TY-V2.0，亮度实测值为3800lm。"
    fact = CompanyFact(fact_id="F1", doc_id="d", doc_name="检测报告.pdf", actual_response_spec=text, raw_excerpt=text)
    key = judgement_key(req, [fact], "XH-TY-V3.0")
    judged = {**_reply(model_verdict="mismatch", model_quote="受检设备型号XH-TY-V2.0", value_verdict="not_stated"), "key": key}
    issues, _ = check_judgement(judged, req, [fact], "XH-TY-V3.0", existing_codes=set())
    assert [i.code for i in issues] == ["JUDGE_MODEL_MISMATCH"]
    # Already caught by the model rule: not reported twice.
    issues, _ = check_judgement(judged, req, [fact], "XH-TY-V3.0", existing_codes={"PRODUCT_MODEL_MISMATCH"})
    assert issues == []
    # The quote shows no other model: the rules cannot back the claim.
    judged["model_quote"] = "亮度实测值为3800lm"
    issues, _ = check_judgement(judged, req, [fact], "XH-TY-V3.0", existing_codes=set())
    assert [i.code for i in issues] == ["JUDGE_NEEDS_REVIEW"]


def test_threshold_parsing():
    assert parse_threshold("投影机亮度不低于3600lm") == (">=", 3600, "lm")
    assert parse_threshold("亮度≥3600ANSI流明") == (">=", 3600, "lm")
    assert parse_threshold("续航8小时以上") == (">=", 8, "h")
    assert parse_threshold("响应时间不超过15ms") == ("<=", 15, "ms")
    assert parse_threshold("亮度不低于3600lm，对比度不低于2000:1，功率不超过300W") is None
    assert values_in("实测 3450 lm，功率280W", "lm") == {3450}
    assert parse_threshold("最低照度0.01lx") is None
    # Contrast ratios: "10000:1" (full-width colon too); a picture format or a time is not one.
    assert parse_threshold("对比度≥10000:1，须提供检测报告") == (">=", 10000, ":1")
    assert parse_threshold("对比度不低于10000：1") == (">=", 10000, ":1")
    assert parse_threshold("画面比例16:9") is None
    assert values_in("投影机对比度实测值为12000:1。", ":1") == {12000}
    assert values_in("画面16:9，开机时间10:15", ":1") == set()


def _lines_pdf(lines: list[str], x: float = 60) -> bytes:
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    for k, t in enumerate(lines):
        page.insert_text((x, 100 + 30 * k), t, fontname="china-s", fontsize=10)
    return doc.tobytes()


def _offline(tmp_path: Path, company_lines: list[str], model: str = "XH-TY-V3.0"):
    orch = BidAgentOrchestrator(store=ProjectStore(db_path=tmp_path / "db.sqlite3"), upload_root=tmp_path / "up")
    state = orch.create_project_from_upload(
        tender_filename="t.pdf",
        tender_bytes=_pdf(CLAUSE),
        company_files=[("检测报告.pdf", _lines_pdf(company_lines))],
        product_model=model,
        use_ocr=False,
    )
    (row,) = state.rows
    return state, row


def test_a_report_header_model_covers_figures_further_down(tmp_path: Path):
    lines = ["第三方检测报告", "受检产品：投影机，型号XH-TY-V3.0。", "投影机亮度实测值为3450lm，第三方检测报告结论见下。"]
    state, row = _offline(tmp_path, lines)
    codes = {i.code for i in row.issues}
    assert "PROOF_WITHOUT_MODEL" not in codes and "PRODUCT_MODEL_MISMATCH" not in codes
    fact = state.facts[row.matched_fact_ids[-1]]
    assert fact.product_model == "XH-TY-V3.0" and fact.model_explicit
    assert "型号见本文件第1页" in fact.evidence_page_hint


def test_a_report_header_naming_another_model_is_a_mismatch(tmp_path: Path):
    lines = ["第三方检测报告", "受检产品：投影机，型号XH-TY-V2.0。", "投影机亮度实测值为3450lm，第三方检测报告结论见下。"]
    _, row = _offline(tmp_path, lines)
    assert "PRODUCT_MODEL_MISMATCH" in {i.code for i in row.issues}


def test_a_file_naming_several_models_lends_none(tmp_path: Path):
    lines = ["产品彩页：XH-TY-V3.0、XH-TY-V2.0 两款投影机。", "投影机亮度实测值为3450lm，第三方检测报告结论见下。"]
    state, _ = _offline(tmp_path, lines)
    figure = next(f for f in state.facts.values() if "3450" in f.raw_excerpt)
    assert "doc_model" not in figure.extra_metrics


def test_same_model_verdict_needs_the_bid_model_in_the_quote():
    req = RequirementItem(req_id="R1", source_id="s", raw_text=CLAUSE, origin="uploaded_pdf")
    fact = CompanyFact(fact_id="F1", doc_id="d", doc_name="检测报告.pdf", actual_response_spec=REPORT, raw_excerpt=REPORT)
    key = judgement_key(req, [fact], "XH-TY-V3.0")
    judged = {**_reply(model_quote="投影机亮度实测值为3450lm", value_verdict="not_stated"), "key": key}
    issues, checked = check_judgement(judged, req, [fact], "XH-TY-V3.0", existing_codes=set())
    assert [i.code for i in issues] == ["JUDGE_QUOTE_NOT_FOUND"]
    assert "model_fact_id" not in checked


def test_only_model_or_figure_clauses_are_judged():
    from bid_agent.judge import wants_judgement

    assert wants_judgement(RequirementItem(req_id="R", source_id="s", raw_text=CLAUSE))
    assert wants_judgement(RequirementItem(req_id="R", source_id="s", raw_text="续航8小时以上"))
    assert not wants_judgement(RequirementItem(req_id="R", source_id="s", raw_text="投标人须承诺提供7×24小时售后服务响应。"))


def test_a_service_clause_does_not_borrow_the_file_model(tmp_path: Path):
    orch = BidAgentOrchestrator(store=ProjectStore(db_path=tmp_path / "db.sqlite3"), upload_root=tmp_path / "up")
    state = orch.create_project_from_upload(
        tender_filename="t.pdf",
        tender_bytes=_pdf("1、投标人须承诺提供7×24小时售后服务响应，售后服务网点覆盖全省。"),
        company_files=[("资料.pdf", _lines_pdf(["原XH-TY-V2.0用户可免费升级。", "我公司承诺提供7×24小时售后服务响应，售后服务网点覆盖全省。"]))],
        product_model="XH-TY-V3.0",
        use_ocr=False,
    )
    (row,) = state.rows
    assert "PRODUCT_MODEL_MISMATCH" not in {i.code for i in row.issues}
    assert all("doc_model" not in state.facts[fid].extra_metrics for fid in row.matched_fact_ids)


def test_a_meets_the_rules_cannot_recompute_goes_to_a_person(tmp_path: Path):
    report = "第三方检测报告：受检投影机型号XH-TY-V3.0，投影机亮度实测值为中心3800lm、边缘3500lm，检测结论合格。"
    quote = "亮度实测值为中心3800lm、边缘3500lm"
    _, _, _, row = _run(tmp_path, _reply(value_verdict="meets", value_quote=quote), report=report)
    issue = next(i for i in row.issues if i.code == "JUDGE_NEEDS_REVIEW")
    assert "无法" in issue.message and quote in issue.message
    assert "computed" not in row.judgement_check
    assert row.status.value == "needs_review"


def test_a_meets_on_a_requirement_without_a_figure_adds_no_issue(tmp_path: Path):
    _, _, _, row = _run(tmp_path, _reply(value_verdict="meets", requirement_quote="须提供第三方检测报告"))
    assert not [i for i in row.issues if i.code.startswith("JUDGE_")]


def test_a_contrast_ratio_is_recomputed(tmp_path: Path):
    clause = "2、★投影机对比度不低于10000:1，须提供第三方检测报告。"
    report = "第三方检测报告：受检投影机型号XH-TY-V3.0，投影机对比度实测值为8000:1。"
    reply = _reply(value_verdict="fails", requirement_quote="投影机对比度不低于10000:1", value_quote="对比度实测值为8000:1")
    gw = FakeJudge(reply)
    orch = BidAgentOrchestrator(store=ProjectStore(db_path=tmp_path / "db.sqlite3"), gateway=gw, upload_root=tmp_path / "up")
    state = orch.create_project_from_upload(
        tender_filename="t.pdf",
        tender_bytes=_pdf(clause),
        company_files=[("检测报告.pdf", _pdf(report, 60))],
        product_model="XH-TY-V3.0",
        use_ocr=False,
        use_llm=True,
    )
    (row,) = state.rows
    assert "JUDGE_VALUE_FAILS" in {i.code for i in row.issues}
    assert row.judgement_check.get("computed")


def _with_stray_report(tmp_path: Path, stray_text: str):
    """The lm clause, its V3.0 report, and another report retrieval pulled in through "第三方检测报告"."""
    _, _, state, row = _run(tmp_path, _reply(), report="第三方检测报告：受检投影机型号XH-TY-V3.0，投影机亮度实测值为3800lm。")
    req = state.requirements[row.req_id]
    matched = [state.facts[f] for f in row.matched_fact_ids]
    stray = CompanyFact(
        fact_id="F-STRAY",
        doc_id=matched[0].doc_id,  # same upload: not replaced by a later one
        doc_name="噪声检测报告.pdf",
        actual_response_spec=stray_text,
        raw_excerpt=stray_text,
        product_model="XH-TY-V2.0",
        model_explicit=True,
        retrieval_score=0.33,
    )
    return state, row, req, [stray, *matched]


def test_an_old_model_report_for_another_figure_does_not_spoil_this_clause(tmp_path: Path):
    state, row, req, facts = _with_stray_report(tmp_path, "第三方检测报告 受检投影机型号XH-TY-V2.0 投影机工作噪声实测值为32dB。")
    row.evidence_judgement = None
    assert "PRODUCT_MODEL_MISMATCH" not in {i.code for i in evaluate_row(state, row, req, facts).issues}
    # The judge quoting that report's model raises nothing either.
    judged = _reply(model_verdict="mismatch", model_quote="受检投影机型号XH-TY-V2.0", value_verdict="meets",
                    value_quote="亮度实测值为3800lm", reason="")
    row.evidence_judgement = {**judged, "key": judgement_key(req, facts, "XH-TY-V3.0")}
    codes = {i.code for i in evaluate_row(state, row, req, facts).issues}
    assert not codes & {"PRODUCT_MODEL_MISMATCH", "JUDGE_MODEL_MISMATCH"}
    assert row.judgement_check.get("model_discounted")


def test_an_old_model_report_giving_this_figure_is_still_a_mismatch(tmp_path: Path):
    state, row, req, facts = _with_stray_report(tmp_path, "第三方检测报告 受检投影机型号XH-TY-V2.0 投影机亮度实测值为3700lm。")
    row.evidence_judgement = None
    assert "PRODUCT_MODEL_MISMATCH" in {i.code for i in evaluate_row(state, row, req, facts).issues}


def test_a_sentence_with_several_figures_is_recomputed_per_unit():
    req = "CPU≥2 颗;主频≥2.4 GHz,≥48 核心,≥96 线程"
    assert compute_figure(req, "配置2颗处理器,主频2.2GHz,48核心,96线程") == ((">=", 2.4, "ghz"), 2.2, False)
    # Figures without a unit of their own cannot all be checked, so a pass is left to a person.
    assert compute_figure(req, "主频2.6GHz,48核心") is None
    # When every figure has a unit and each is stated once, all passing is a pass.
    assert compute_figure("内存≥1024 GB,频率≥4800 MHz", "内存2048GB DDR5 4800MHz") == ((">=", 1024.0, "gb"), 2048.0, True)
    # Alternatives are never failed on one branch.
    assert compute_figure("FP8≥3900TFLOPS 或 主频≥2.4GHz", "主频2.2GHz") is None
