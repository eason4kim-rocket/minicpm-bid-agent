"""★/▲ clause extraction on layouts seen in real 2025–2026 public tenders (research/generalization)."""

from __future__ import annotations

import sys
from pathlib import Path

import fitz

APP_SRC = Path(__file__).resolve().parents[1] / "src"
if str(APP_SRC) not in sys.path:
    sys.path.insert(0, str(APP_SRC))

from bid_agent.agent import BidAgentOrchestrator
from bid_agent.ingestion import (
    _clean_clause_title,
    extract_requirements_from_uploaded_fragments,
    parse_uploaded_tender_pdf,
)
from bid_agent.models import DocumentFragment
from bid_agent.storage import ProjectStore


def _frag(n: int, text: str, bbox: list[float] | None = None, page: int = 1) -> DocumentFragment:
    return DocumentFragment(
        fragment_id=f"s:p{page:03d}:r{n:03d}",
        doc_id="d",
        source_id="s",
        pdf_page=page,
        region_id=f"r{n:03d}",
        bbox=bbox or [],
        raw_text=text,
        normalized_text=text,
    )


def _extract(*frags: DocumentFragment):
    return list(extract_requirements_from_uploaded_fragments({f.fragment_id: f for f in frags}, "s").values())


def test_mark_before_number_starts_its_own_clause():
    reqs = _extract(
        _frag(1, "（4）额定载质量（kg）≥3000\n★（5）整备质量（kg）≥6500\n（2）★厢体容积≥10m3"),
    )
    starred = [r for r in reqs if r.is_mandatory]
    assert [r.raw_text for r in starred] == ["★（5）整备质量（kg）≥6500", "（2）★厢体容积≥10m3"]
    assert starred[0].title.startswith("整备质量")


def test_short_marked_table_cell_takes_content_from_same_row():
    label = _frag(1, "▲质保期", [88, 302, 130, 313])
    above = _frag(2, "少1 年（如技术参数中另有要求，按其规定）。质保期", [156, 289, 531, 300])
    same_row = _frag(3, "自设备验收合格并能正常使用之日起计算。", [156, 307, 531, 318])
    reqs = _extract(label, above, same_row)
    tri = [r for r in reqs if r.is_triangle]
    assert len(tri) == 1
    assert tri[0].raw_text.startswith("▲质保期自设备验收合格")
    assert tri[0].fragment_ids == [label.fragment_id, same_row.fragment_id]
    # The borrowed cell is not also emitted as a separate requirement.
    assert not any(r.fragment_ids == [same_row.fragment_id] for r in reqs)


def test_numbered_heading_takes_next_line_but_not_a_numbered_one():
    heading = _frag(1, "1.★服务期限", [75, 646, 138, 656])
    body = _frag(2, "本项目服务期限为2025 年7 月1 日至2026 年2 月28 日。", [75, 666, 547, 677])
    heading2 = _frag(3, "▲43.配置清单：", [196, 700, 275, 710])
    item = _frag(4, "1.主机一台，含必要附件和安装服务；", [196, 718, 400, 728])
    reqs = _extract(heading, body, heading2, item)
    by_first = {r.fragment_ids[0]: r for r in reqs}
    assert by_first[heading.fragment_id].is_mandatory
    assert "服务期限为2025" in by_first[heading.fragment_id].raw_text
    assert by_first[heading2.fragment_id].is_triangle
    assert by_first[heading2.fragment_id].fragment_ids == [heading2.fragment_id]
    assert item.fragment_id in by_first


def test_explanations_and_catalogue_codes_do_not_flag():
    reqs = _extract(
        _frag(1, "标注“▲”号条款为实质性内容要求，必须满足，否则视为响应不满足。"),
        _frag(2, "▲7、支持Windows、麒麟、统信、鸿蒙等操作系统。\n以上▲内容需提供权威第三方出具的检测报告"),
    )
    assert [r.is_triangle for r in reqs] == [False, True]

    catalogue = [
        _frag(i, text, page=9)
        for i, text in enumerate(
            [
                "★A02010105 台式计算机《微型计算机能效限定值及能效等级》(GB28380)",
                "★A02010108 便携式计算机《微型计算机能效限定值及能效等级》(GB28380)",
                "★电热水器《储水式电热水器能效限定值及能效等级》要求",
                "★普通照明用双端荧光灯 应满足能效限定值要求",
            ],
            start=1,
        )
    ]
    assert not any(r.is_mandatory for r in _extract(*catalogue))


def test_line_final_mark_after_terminator_belongs_to_next_clause():
    reqs = _extract(_frag(1, "3、接口具有方向性和自锁功能，支持热插拔；▲\n4、支持硬件数据调零和软件数据调零；"))
    assert [(r.raw_text[:2], r.is_triangle) for r in reqs] == [("3、", False), ("▲4", True)]
    # Without a terminator the mark trails its own clause.
    reqs = _extract(_frag(1, "3、单通道采样速率不低于20KHz▲\n4、支持硬件数据调零和软件数据调零；"))
    assert [r.is_triangle for r in reqs] == [True, False]


def _pdf_with_lines(path: Path, lines: list[tuple[float, str]]) -> Path:
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    for y, text in lines:
        page.insert_text((75, y), text, fontname="china-s", fontsize=10)
    doc.save(path)
    return path


def test_marked_heading_in_footer_zone_is_not_taken_for_a_page_number(tmp_path: Path):
    pdf = _pdf_with_lines(
        tmp_path / "t.pdf",
        [
            (300, "1、供应商应提供不少于三名驻场人员并满足考勤要求。"),
            (736, "2.★付款方式"),
            (756, "合同签订后按季度支付服务费用。"),
            (820, "12"),
        ],
    )
    _, fragments, _ = parse_uploaded_tender_pdf(pdf, doc_id="d", source_id="s")
    reqs = extract_requirements_from_uploaded_fragments(fragments, "s")
    star = [r for r in reqs.values() if r.is_mandatory]
    assert len(star) == 1 and "付款方式" in star[0].raw_text and "按季度支付" in star[0].raw_text


def test_llm_drafting_is_budgeted_with_marked_rows_first(tmp_path: Path, monkeypatch):
    lines = [(100 + 30 * i, f"{i}、供应商必须提供第{i}项常规服务并满足响应要求。") for i in range(1, 6)]
    lines.append((300, "6、▲供应商必须提供7×24小时驻场运维服务。"))
    pdf = _pdf_with_lines(tmp_path / "t.pdf", lines)
    orch = BidAgentOrchestrator(store=ProjectStore(db_path=tmp_path / "db.sqlite3"), upload_root=tmp_path / "up")
    drafted: list[str] = []

    def fake_draft(req, facts, *, use_llm=True):
        if use_llm:
            drafted.append(req.raw_text)
        return None, "deterministic_rule_engine"

    monkeypatch.setattr(orch.gateway, "draft_grounded_response", fake_draft)
    state = orch.create_project_from_upload(
        tender_filename="t.pdf",
        tender_bytes=pdf.read_bytes(),
        use_llm=True,
        use_ocr=False,
        llm_row_budget=1,
    )
    assert len(state.requirements) == 6  # extraction is not truncated by the drafting budget
    assert len(drafted) == 1 and drafted[0].startswith("6、▲")
    budget = [s for s in state.agent_steps if s.action == "llm_draft_budget"]
    assert budget and budget[0].details == {"llm_drafted": 1, "requirements": 6}
    assert not any(s.action == "partial_extraction_warning" for s in state.agent_steps)


def _ruled_pdf(path: Path, rules: list[float], cells: list[tuple[float, float, str]]) -> Path:
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    for y in rules:
        page.draw_line((70, y), (525, y))
    for x, y, text in cells:
        page.insert_text((x, y), text, fontname="china-s", fontsize=10)
    doc.save(path)
    return path


def _upload_reqs(pdf: Path):
    _, fragments, _ = parse_uploaded_tender_pdf(pdf, doc_id="d", source_id="s")
    return list(extract_requirements_from_uploaded_fragments(fragments, "s").values())


def test_ruled_row_label_centred_in_multi_line_cell_owns_the_whole_cell(tmp_path: Path):
    # H02: "▲4.1" sits vertically centred, so the cell's lines are above and below it; "▲3.14.3"
    # owns numbered sub-items; a wrapped label ("▲交货时间和"/"交货地点") is one clause with its cell.
    pdf = _ruled_pdf(
        tmp_path / "t.pdf",
        [100, 160, 220, 280],
        [
            (80, 133, "▲4.1"),
            (200, 118, "自动化：将即可用试剂条插入仪器中，系统自动进行"),
            (200, 150, "整个免疫分析的预温、吸样、量度、分析及打印结果。"),
            (80, 193, "▲3.14.3"),
            (200, 178, "1.配备重力顶盖用于压缩研磨室空间。"),
            (200, 208, "2.重力顶盖可选带有溢流渠。"),
            (80, 243, "▲交货时间和"),
            (80, 257, "交货地点"),
            (200, 236, "1、交货时间：自合同签订之日起30日内交货。"),
            (200, 264, "2、交货地点：采购人指定地点。"),
        ],
    )
    reqs = _upload_reqs(pdf)
    tri = [r.raw_text for r in reqs if r.is_triangle]
    assert len(tri) == 3, tri
    assert tri[0].startswith("▲4.1") and "试剂条" in tri[0] and "打印结果" in tri[0]
    assert tri[1].startswith("▲3.14.3") and "1.配备" in tri[1] and "2.重力顶盖" in tri[1]
    assert tri[2].startswith("▲交货时间和交货地点") and "30日内" in tri[2] and "指定地点" in tri[2]
    # Nothing from those rows is left over as a separate, unmarked clause.
    assert len(reqs) == 3


def test_outer_border_alone_is_not_taken_for_one_row(tmp_path: Path):
    # Only the table's outer border is ruled: the "row" holds several rows, so a heading must not
    # swallow the next row's numbered clause and pass its ▲ on to it.
    pdf = _ruled_pdf(
        tmp_path / "t.pdf",
        [100, 220],
        [
            (80, 120, "▲交货时间"),
            (200, 120, "自合同签订之日起30日内交货安装调试完毕。"),
            (80, 180, "售后服务"),
            (200, 180, "1、供应商应在国内设有备件仓库并及时响应维修需求。"),
        ],
    )
    reqs = _upload_reqs(pdf)
    by_text = {r.raw_text: r for r in reqs}
    assert [r.raw_text for r in reqs if r.is_triangle] == ["▲交货时间自合同签订之日起30日内交货安装调试完毕。"]
    assert not by_text["1、供应商应在国内设有备件仓库并及时响应维修需求。"].is_triangle


import pytest  # noqa: E402


@pytest.mark.parametrize("label_x", [300, 340])  # 340: the label merges with the mark's line into one block
def test_marked_cell_split_into_line_blocks_keeps_every_line(tmp_path: Path, label_x: float):
    # H05: each line of the clause cell is its own text block, and "深度模式" may fuse with the first
    # one ("深度模式\n▲能够针对复杂"). The clause must still run to the end of the cell, lone ")" included.
    pdf = _ruled_pdf(
        tmp_path / "t.pdf",
        [100, 220, 300],
        [
            (label_x, 133, "深度模式"),
            (420, 133, "▲能够针对复杂"),
            (420, 151, "问题进行任务拆"),
            (420, 169, "解并输出最终答"),
            (420, 187, "案。（提供截图"),
            (420, 205, ")"),
            (340, 240, "快捷模式"),
            (420, 240, "根据用户问题快速匹配最适合的智能体进行调用。"),
        ],
    )
    tri = [r for r in _upload_reqs(pdf) if r.is_triangle]
    assert [r.raw_text for r in tri] == ["▲能够针对复杂问题进行任务拆解并输出最终答案。(提供截图)"]
    assert len(tri[0].fragment_ids) == 5


def test_cell_tail_lines_are_never_also_their_own_clause(tmp_path: Path, monkeypatch):
    # A marked cell's continuation lines (label_tail) are glued into the clause whole, so they must be
    # consumed whatever their length; a tiny _CONTINUATION_MAX makes every line "long".
    from bid_agent import ingestion

    monkeypatch.setattr(ingestion, "_CONTINUATION_MAX", 10)
    pdf = _ruled_pdf(
        tmp_path / "t.pdf",
        [100, 220],
        [
            (300, 133, "深度模式"),
            (380, 133, "▲能够针对复杂问题进行任务拆解并"),
            (380, 151, "输出最终答案并且支持多轮追问与结果修正"),
            (380, 169, "（须提供功能截图并加盖供应商公章原件）"),
        ],
    )
    reqs = _upload_reqs(pdf)
    tri = [r for r in reqs if r.is_triangle]
    assert len(tri) == 1 and "加盖供应商公章" in tri[0].raw_text, [r.raw_text for r in reqs]
    assert len(tri[0].fragment_ids) == 3
    assert len(reqs) == 1, [r.raw_text for r in reqs]


def test_short_numbered_clause_with_a_comparison_is_kept(tmp_path: Path):
    # "4、整机质保不少于3年。" is 12 characters with no ★/▲ and no ≥, but it sets a figure.
    pdf = _pdf_with_lines(
        tmp_path / "t.pdf",
        [
            (300, "1、★投影机亮度≥3600lm，须提供第三方检测报告。"),
            (330, "4、整机质保不少于3年。"),
            (360, "5、目录"),
        ],
    )
    texts = [r.raw_text for r in _upload_reqs(pdf)]
    assert any("整机质保不少于3年" in t for t in texts)
    assert not any(t.strip() == "5、目录" for t in texts)


def test_a_ratio_colon_does_not_cut_the_clause_title():
    assert _clean_clause_title("2、投影机对比度不低于10000:1，须提供第三方检测报告。", 2).startswith("投影机对比度不低于10000:1")
    assert _clean_clause_title("1）门诊费用统计：支持按科室统计", 1) == "门诊费用统计"
    assert _clean_clause_title("对比度10000:1：须满足", 1) == "对比度10000:1"


def test_wrapped_decimal_and_section_heading_are_not_clauses():
    # Real tender (南京师范大学 GPU 工作站): a figure wraps to "7.68TB…", under a section heading.
    reqs = _extract(
        _frag(1, "二、采购标的需满足的质量、安全、技术规格、物理特性等要求"),
        _frag(2, "（3）▲硬盘：提供NVMe 3.84TB 硬盘≥2 块（支持RAID1），提供NVMe\n7.68TB 硬盘≥6 块；"),
    )
    assert [r.raw_text for r in reqs] == ["（3）▲硬盘：提供NVMe 3.84TB 硬盘≥2 块（支持RAID1），提供NVMe7.68TB 硬盘≥6 块；"]
