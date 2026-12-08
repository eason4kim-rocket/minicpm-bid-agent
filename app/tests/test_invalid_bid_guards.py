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
