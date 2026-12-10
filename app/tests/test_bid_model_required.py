"""所投型号 left empty: model checks must not be skipped silently; the confirmed export stays locked."""

from __future__ import annotations

import sys
from pathlib import Path

import fitz
import pytest
from fastapi.testclient import TestClient

APP_SRC = Path(__file__).resolve().parents[1] / "src"
if str(APP_SRC) not in sys.path:
    sys.path.insert(0, str(APP_SRC))

from bid_agent.agent import BidAgentOrchestrator  # noqa: E402
from bid_agent.exporters import compute_export_preflight  # noqa: E402
from bid_agent.server import create_app  # noqa: E402
from bid_agent.storage import ProjectStore  # noqa: E402

REPORT_CLAUSE = "1、★所投设备须提供权威第三方检测机构出具的整机防护等级检测报告，防护等级不低于IP65。"
SERVICE_CLAUSE = "1、投标人须承诺提供7×24小时售后服务响应。"


def _pdf(text: str) -> bytes:
    doc = fitz.open()
    doc.new_page(width=595, height=842).insert_text((75, 100), text, fontname="china-s", fontsize=10)
    return doc.tobytes()


def _company(text: str) -> bytes:
    doc = fitz.open()
    doc.new_page(width=595, height=842).insert_text((60, 100), text, fontname="china-s", fontsize=11)
    return doc.tobytes()


REPORT = "检测报告：受检设备型号XH-YB-V2.0，整机防护等级检测结果为IP65，检测结论合格。"


def _project(tmp_path: Path, clause: str = REPORT_CLAUSE, model: str = ""):
    orch = BidAgentOrchestrator(store=ProjectStore(db_path=tmp_path / "db.sqlite3"), upload_root=tmp_path / "up")
    state = orch.create_project_from_upload(
        tender_filename="t.pdf",
        tender_bytes=_pdf(clause),
        company_files=[("资料.pdf", _company(REPORT))],
        product_model=model,
        use_ocr=False,
    )
    return orch, state


def test_empty_model_is_an_explicit_error_and_locks_the_confirmed_export(tmp_path: Path):
    orch, state = _project(tmp_path)
    (row,) = state.rows
    assert "BID_MODEL_MISSING" in {i.code for i in row.issues}
    assert row.status.value == "missing_material"
    pf = compute_export_preflight(state)
    assert pf["model_missing"] == [row.req_id]
    assert not pf["can_export_confirmed"]
    assert any("未填写所投型号" in w for w in pf["warnings"])
    with pytest.raises(ValueError, match="所投型号"):
        orch.confirm_row(state.project_id, row.row_id, allow_negative_deviation=True)


def test_filling_the_model_rechecks_and_catches_the_wrong_report(tmp_path: Path):
    orch, state = _project(tmp_path)
    state = orch.set_product_model(state.project_id, " XH-YB-V3.2 ")
    assert state.product_model == "XH-YB-V3.2"
    (row,) = state.rows
    codes = {i.code for i in row.issues}
    assert "BID_MODEL_MISSING" not in codes
    assert "PRODUCT_MODEL_MISMATCH" in codes, "the V2.0 report is now judged against the bid model"
    assert compute_export_preflight(state)["model_missing"] == []
    with pytest.raises(ValueError):
        orch.set_product_model(state.project_id, "  ")


def test_changing_the_model_voids_earlier_confirmations(tmp_path: Path):
    orch, state = _project(tmp_path, model="XH-YB-V2.0")
    (row,) = state.rows
    state = orch.confirm_row(state.project_id, row.row_id)
    assert state.rows[0].confirmed_at
    state = orch.set_product_model(state.project_id, "XH-YB-V3.2")
    (row,) = state.rows
    assert row.confirmed_at is None and row.needs_recheck
    assert "XH-YB-V3.2" in row.recheck_reason
    assert row.status.value != "confirmed"


def test_a_service_clause_does_not_need_a_model(tmp_path: Path):
    _, state = _project(tmp_path, clause=SERVICE_CLAUSE)
    for row in state.rows:
        assert "BID_MODEL_MISSING" not in {i.code for i in row.issues}


def test_product_model_endpoint(tmp_path: Path):
    orch, state = _project(tmp_path)
    app = create_app(store=orch.store, export_root=tmp_path / "exp", upload_root=tmp_path / "up")
    client = TestClient(app)
    res = client.post(f"/api/projects/{state.project_id}/product_model", json={"product_model": "XH-YB-V3.2"})
    assert res.status_code == 200, res.text
    assert res.json()["project"]["product_model"] == "XH-YB-V3.2"
    assert res.json()["preflight"]["model_missing"] == []
    bad = client.post(f"/api/projects/{state.project_id}/product_model", json={"product_model": ""})
    assert bad.status_code == 400


def test_draft_sees_only_the_bid_model_and_a_draft_naming_another_model_is_held(tmp_path: Path, monkeypatch):
    orch = BidAgentOrchestrator(store=ProjectStore(db_path=tmp_path / "db.sqlite3"), upload_root=tmp_path / "up")
    seen: list[str] = []

    def fake_draft(req, facts, *, use_llm=True):
        seen.extend(f.raw_excerpt for f in facts)
        return "我方XH-YB-V2.0、XH-YB-V3.2防护等级均为IP65，附检测报告。", "minicpm_local_regression"

    monkeypatch.setattr(orch.gateway, "draft_grounded_response", fake_draft)
    state = orch.create_project_from_upload(
        tender_filename="t.pdf",
        tender_bytes=_pdf(REPORT_CLAUSE),
        company_files=[
            ("资料.pdf", _company(REPORT)),
            ("新报告.pdf", _company(REPORT.replace("XH-YB-V2.0", "XH-YB-V3.2"))),
        ],
        product_model="XH-YB-V3.2",
        use_ocr=False,
    )
    assert seen and all("V2.0" not in t for t in seen), "the old-model report is not handed to the drafting model"
    (row,) = state.rows
    held = [i for i in row.issues if i.code == "DRAFT_NAMES_OTHER_MODEL"]
    assert held and "XH-YB-V2.0" in held[0].message
    assert row.status.value != "supported"
