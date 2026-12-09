"""Known-template editable Word (.docx), Audit Ledger (.xlsx), Checklist (.md), and JSON exporters."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Optional
from uuid import uuid4

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Cm, Pt, RGBColor
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .models import ExportRecord, ProjectState, RowStatus
from .rules import compute_evidence_hash, compute_response_hash
from .seed_data import TEMPLATE_SPECS

DEFAULT_EXPORT_ROOT = Path(__file__).resolve().parents[2] / ".runtime" / "exports"

STATUS_ZH = {
    RowStatus.SUPPORTED.value: "有据待确认",
    RowStatus.MISSING_MATERIAL.value: "缺材料",
    RowStatus.MISMATCH.value: "信息不一致",
    RowStatus.NEEDS_REVIEW.value: "待复核",
    RowStatus.CONFIRMED.value: "已确认",
}

STATUS_FILL = {
    RowStatus.CONFIRMED.value: "D9F2E6",
    RowStatus.SUPPORTED.value: "E6F2FF",
    RowStatus.MISSING_MATERIAL.value: "FDE2E2",
    RowStatus.MISMATCH.value: "FCE5CD",
    RowStatus.NEEDS_REVIEW.value: "EFE6FA",
}


def _safe_excel_cell(value: object) -> object:
    if isinstance(value, str) and value[:1] in {"=", "+", "-", "@"}:
        return "'" + value
    return value


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _set_cell_shading(cell, fill_hex: str) -> None:
    tcPr = cell._tc.get_or_add_tcPr()
    shd = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{fill_hex}"/>')
    tcPr.append(shd)


def _set_cell_margins(cell, top: int = 80, bottom: int = 80, left: int = 110, right: int = 110) -> None:
    tcPr = cell._tc.get_or_add_tcPr()
    tcMar = OxmlElement("w:tcMar")
    for side, val in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
        node = OxmlElement(f"w:{side}")
        node.set(qn("w:w"), str(val))
        node.set(qn("w:type"), "dxa")
        tcMar.append(node)
    tcPr.append(tcMar)


def _set_table_borders(table, color: str = "64748B") -> None:
    tblPr = table._tbl.tblPr
    borders = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        f'<w:top w:val="single" w:sz="6" w:space="0" w:color="{color}"/>'
        f'<w:left w:val="single" w:sz="6" w:space="0" w:color="{color}"/>'
        f'<w:bottom w:val="single" w:sz="6" w:space="0" w:color="{color}"/>'
        f'<w:right w:val="single" w:sz="6" w:space="0" w:color="{color}"/>'
        f'<w:insideH w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>'
        f'<w:insideV w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>'
        f"</w:tblBorders>"
    )
    tblPr.append(borders)


def _set_a4(section, *, landscape: bool = False) -> None:
    """Chinese tender documents are A4; python-docx defaults to US Letter."""
    short, long_ = Cm(21.0), Cm(29.7)
    section.orientation = WD_ORIENT.LANDSCAPE if landscape else WD_ORIENT.PORTRAIT
    section.page_width, section.page_height = (long_, short) if landscape else (short, long_)


def _apply_column_widths(table, col_widths) -> None:
    """Keep tblGrid, tblW and every cell's tcW in step, so Word/WPS/LibreOffice agree on column widths."""
    tbl = table._tbl
    for grid_col, width in zip(tbl.tblGrid.findall(qn("w:gridCol")), col_widths):
        grid_col.set(qn("w:w"), str(int(width.twips)))
    tblW = tbl.tblPr.find(qn("w:tblW"))
    if tblW is None:
        tblW = OxmlElement("w:tblW")
        tbl.tblPr.append(tblW)
    tblW.set(qn("w:type"), "dxa")
    tblW.set(qn("w:w"), str(int(sum(w.twips for w in col_widths))))
    for tr in tbl.tr_lst:
        col = 0
        for tc in tr.tc_lst:
            span = tc.grid_span
            tc.width = sum(col_widths[col : col + span], Cm(0))
            col += span


def _mark_header_row(row) -> None:
    trPr = row._tr.get_or_add_trPr()
    trPr.append(OxmlElement("w:tblHeader"))
    trPr.append(OxmlElement("w:cantSplit"))


def _mark_cant_split(row) -> None:
    trPr = row._tr.get_or_add_trPr()
    trPr.append(OxmlElement("w:cantSplit"))


def _style_run(run, *, size: float = 9.5, bold: bool = False, color: Optional[tuple[int, int, int]] = None) -> None:
    run.font.name = "SimSun"
    run._element.rPr.rFonts.set(qn("w:eastAsia"), "宋体")
    run.font.size = Pt(size)
    run.bold = bold
    if color:
        run.font.color.rgb = RGBColor(*color)


def _write_cell(cell, text: str, *, bold: bool = False, align=WD_ALIGN_PARAGRAPH.LEFT, size: float = 9.0, fill: str | None = None, color=None) -> None:
    cell.text = ""
    cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
    p = cell.paragraphs[0]
    p.alignment = align
    p.paragraph_format.space_before = Pt(2)
    p.paragraph_format.space_after = Pt(2)
    p.paragraph_format.line_spacing = 1.15
    run = p.add_run(text)
    _style_run(run, size=size, bold=bold, color=color)
    _set_cell_margins(cell)
    if fill:
        _set_cell_shading(cell, fill)


def compute_export_preflight(state: ProjectState) -> dict:
    """Inspect all rows and report exact blockers/warnings before exporting."""
    missing = [r.req_id for r in state.rows if r.status == RowStatus.MISSING_MATERIAL]
    mismatch = [r.req_id for r in state.rows if r.status == RowStatus.MISMATCH]
    needs_review = [r.req_id for r in state.rows if r.status == RowStatus.NEEDS_REVIEW]
    recheck = [r.req_id for r in state.rows if r.needs_recheck]
    stale_confirmation = []
    for row in state.rows:
        if row.status != RowStatus.CONFIRMED:
            continue
        matched = [state.facts[fid] for fid in row.matched_fact_ids if fid in state.facts]
        response_stale = (
            not row.confirmed_response_hash
            or row.confirmed_response_hash != compute_response_hash(row)
        )
        evidence_stale = (
            not row.confirmed_evidence_hash
            or row.confirmed_evidence_hash != compute_evidence_hash(matched)
        )
        if response_stale or evidence_stale:
            stale_confirmation.append(row.req_id)
    recheck = list(dict.fromkeys([*recheck, *stale_confirmation]))
    unconfirmed = [r.req_id for r in state.rows if r.status != RowStatus.CONFIRMED]
    copy_paste = [r.req_id for r in state.rows if any(i.category == "copy_paste" for i in r.issues)]
    # A ★/实质性 clause answered with 负偏离 is invalid in every tender seen (research/invalid_bid_reasons):
    # an honest declaration, but submitting it as a "confirmed" deviation table only gets the bid voided.
    model_missing = [r.req_id for r in state.rows if any(i.code == "BID_MODEL_MISSING" for i in r.issues)]
    mandatory_negative = [
        r.req_id for r in state.rows if r.is_mandatory and r.deviation in {"负偏差", "负偏离"}
    ]

    warnings: list[str] = []
    if model_missing:
        warnings.append(
            f"未填写所投型号，{len(model_missing)} 项证明材料无法核对型号（{', '.join(model_missing[:8])}），"
            "请先在项目顶部填写所投型号"
        )
    if missing:
        warnings.append(f"存在 {len(missing)} 项缺失企业资料：{', '.join(missing[:8])}")
    if mismatch:
        warnings.append(f"存在 {len(mismatch)} 项型号/主体/参数不一致：{', '.join(mismatch[:8])}")
    if needs_review:
        warnings.append(f"存在 {len(needs_review)} 项待复核（含条件/OCR警示/变更失效）：{', '.join(needs_review[:8])}")
    if recheck:
        warnings.append(f"存在 {len(recheck)} 项响应或证据确认快照失效：{', '.join(recheck[:8])}")
    if copy_paste:
        warnings.append(f"存在 {len(copy_paste)} 项疑似照抄招标原文风险：{', '.join(copy_paste[:8])}")
    if mandatory_negative:
        warnings.append(
            f"存在 {len(mandatory_negative)} 项★/实质性条款填写负偏离，按招标文件将作无效投标处理："
            f"{', '.join(mandatory_negative[:8])}"
        )
    if unconfirmed and not (missing or mismatch or needs_review):
        warnings.append(f"尚有 {len(unconfirmed)} 项已有证据支撑但未点击人工最终确认。")

    can_export_confirmed = (
        len(unconfirmed) == 0
        and len(copy_paste) == 0
        and len(mandatory_negative) == 0
        and len(model_missing) == 0
        and len(recheck) == 0
        and len(stale_confirmation) == 0
        and len(state.rows) > 0
    )
    return {
        "can_export_draft": len(state.rows) > 0,
        "can_export_confirmed": can_export_confirmed,
        "total_rows": len(state.rows),
        "confirmed_rows": len(state.rows) - len(unconfirmed),
        "missing": missing,
        "mismatch": mismatch,
        "needs_review": needs_review,
        "recheck": recheck,
        "copy_paste": copy_paste,
        "mandatory_negative": mandatory_negative,
        "model_missing": model_missing,
        "warnings": warnings,
    }


def _export_docx_henan_f02(state: ProjectState, dest: Path, mode: str, warnings: list[str]) -> None:
    """Export editable Henan PDF p.51 6-column 技术偏差表 with exact 2-row merged header."""
    spec = TEMPLATE_SPECS["HN-F02"]
    doc = Document()
    section = doc.sections[0]
    _set_a4(section)
    section.top_margin = Cm(2.0)
    section.bottom_margin = Cm(2.0)
    section.left_margin = Cm(1.8)
    section.right_margin = Cm(1.8)

    # Banner clearly distinguishing draft vs confirmed export
    banner = doc.add_paragraph()
    banner.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    if mode == "confirmed":
        r = banner.add_run("【已核验确认版】所有条目均已完成证据复核与人工确认 · 导出后可在 Word/WPS 中继续编辑与签章")
        _style_run(r, size=8.5, bold=True, color=(15, 118, 110))
    else:
        r = banner.add_run(
            f"【编制草稿版 · 不可直接递交】存在 {len(warnings)} 类未完成或待复核提醒，详见审计台账与补件清单"
        )
        _style_run(r, size=8.5, bold=True, color=(180, 83, 9))

    title = doc.add_paragraph()
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r_title = title.add_run(spec.name)
    _style_run(r_title, size=15, bold=True)

    meta_p1 = doc.add_paragraph()
    _style_run(meta_p1.add_run(f"项目名称：{state.name}"), size=10.5)
    meta_p2 = doc.add_paragraph()
    _style_run(meta_p2.add_run(f"项目编号：{state.project_code or '（请填写招标项目编号）'}"), size=10.5)

    # 6-column table with exact 2-row merged header from Henan PDF p.51!
    table = doc.add_table(rows=2, cols=6)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    _set_table_borders(table)

    col_widths = [Cm(1.2), Cm(2.6), Cm(4.8), Cm(4.8), Cm(1.8), Cm(2.2)]

    # Merge vertical cells on cols 0,1,4,5 and horizontal merge cols 2-3 on row 0
    table.cell(0, 0).merge(table.cell(1, 0))
    table.cell(0, 1).merge(table.cell(1, 1))
    table.cell(0, 2).merge(table.cell(0, 3))
    table.cell(0, 4).merge(table.cell(1, 4))
    table.cell(0, 5).merge(table.cell(1, 5))

    _write_cell(table.cell(0, 0), "序号", bold=True, align=WD_ALIGN_PARAGRAPH.CENTER, fill="EFF6FF")
    _write_cell(table.cell(0, 1), "名称", bold=True, align=WD_ALIGN_PARAGRAPH.CENTER, fill="EFF6FF")
    _write_cell(table.cell(0, 2), "技术参数及要求", bold=True, align=WD_ALIGN_PARAGRAPH.CENTER, fill="EFF6FF")
    _write_cell(table.cell(1, 2), "招标技术要求", bold=True, align=WD_ALIGN_PARAGRAPH.CENTER, fill="F8FAFC")
    _write_cell(table.cell(1, 3), "投标技术指标", bold=True, align=WD_ALIGN_PARAGRAPH.CENTER, fill="F8FAFC")
    _write_cell(table.cell(0, 4), "对招标文件偏差", bold=True, align=WD_ALIGN_PARAGRAPH.CENTER, fill="EFF6FF")
    _write_cell(table.cell(0, 5), "偏差说明", bold=True, align=WD_ALIGN_PARAGRAPH.CENTER, fill="EFF6FF")

    _mark_header_row(table.rows[0])
    _mark_header_row(table.rows[1])

    for row_data in state.rows:
        tr = table.add_row()
        _mark_cant_split(tr)
        resp_text = (row_data.user_response or "").strip() or "【待补充企业真实参数与证明材料】"
        dev_text = row_data.deviation or "待补充"
        note_text = row_data.deviation_note or ""
        if row_data.status != RowStatus.CONFIRMED and mode == "draft":
            note_text = f"[{STATUS_ZH.get(row_data.status.value, row_data.status.value)}] {note_text}".strip()

        vals = [
            row_data.seq_no,
            row_data.item_name,
            row_data.tender_requirement,
            resp_text,
            dev_text,
            note_text,
        ]
        for c_idx, val in enumerate(vals):
            align = WD_ALIGN_PARAGRAPH.CENTER if c_idx in {0, 4} else WD_ALIGN_PARAGRAPH.LEFT
            _write_cell(tr.cells[c_idx], val, align=align, size=8.5)

    _apply_column_widths(table, col_widths)

    # Original mandatory note from PDF p.51
    note_p = doc.add_paragraph()
    note_p.paragraph_format.space_before = Pt(10)
    _style_run(note_p.add_run(spec.notes), size=9.0)

    # Signature placeholders from PDF p.51
    for sig_line in (
        f"投标人：{state.bidder_name}（单位电子签章）",
        "法定代表人或其委托代理人：（电子签名或盖章）",
        "年    月    日",
    ):
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        p.paragraph_format.space_before = Pt(6)
        _style_run(p.add_run(sig_line), size=10.5)

    doc.save(dest)


def _export_docx_shaanxi_f01(state: ProjectState, dest: Path, mode: str, warnings: list[str]) -> None:
    """Export editable Shaanxi PDF p.97 (printed p.95) 8-column 技术指标偏离表 in landscape."""
    spec = TEMPLATE_SPECS["SX-F01"]
    doc = Document()
    section = doc.sections[0]
    _set_a4(section, landscape=True)
    section.top_margin = Cm(1.8)
    section.bottom_margin = Cm(1.8)
    section.left_margin = Cm(1.5)
    section.right_margin = Cm(1.5)

    banner = doc.add_paragraph()
    banner.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    label = "【已核验确认版】" if mode == "confirmed" else f"【编制草稿版 · 含 {len(warnings)} 类提醒】"
    _style_run(banner.add_run(f"{label} 跨模板导出验证：陕西 8 列技术指标偏离表（PDF第97页/印刷第95页）"), size=8.5, bold=True)

    title = doc.add_paragraph()
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _style_run(title.add_run(spec.name), size=15, bold=True)

    p_meta = doc.add_paragraph()
    _style_run(p_meta.add_run(f"项目编号：{state.project_code}    项目名称及标段：{state.name}"), size=10.0)

    table = doc.add_table(rows=1, cols=8)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    _set_table_borders(table)

    col_widths = [Cm(1.1), Cm(2.8), Cm(2.4), Cm(6.0), Cm(5.8), Cm(1.8), Cm(3.0), Cm(3.5)]
    _mark_header_row(table.rows[0])
    for idx, header in enumerate(spec.columns):
        _write_cell(table.rows[0].cells[idx], header, bold=True, align=WD_ALIGN_PARAGRAPH.CENTER, fill="EFF6FF")

    for row_data in state.rows:
        tr = table.add_row()
        _mark_cant_split(tr)
        vals = [
            row_data.seq_no,
            row_data.item_name,
            row_data.product_model or state.product_model,
            row_data.tender_requirement,
            (row_data.user_response or "").strip() or "【待补充实际技术响应】",
            row_data.deviation or "待补充",
            row_data.deviation_note or "",
            row_data.evidence_note or "待补充佐证材料",
        ]
        for idx, val in enumerate(vals):
            align = WD_ALIGN_PARAGRAPH.CENTER if idx in {0, 5} else WD_ALIGN_PARAGRAPH.LEFT
            _write_cell(tr.cells[idx], val, align=align, size=8.5)

    _apply_column_widths(table, col_widths)

    note_p = doc.add_paragraph()
    note_p.paragraph_format.space_before = Pt(8)
    _style_run(note_p.add_run(spec.notes), size=9.0)
    doc.save(dest)


def _export_audit_xlsx(state: ProjectState, dest: Path, mode: str, preflight: dict) -> None:
    wb = Workbook()

    # Sheet 1: Summary
    ws_sum = wb.active
    ws_sum.title = "核验总览"
    summary_rows = [
        ("项目名称", state.name),
        ("项目编号", state.project_code),
        ("投标人（演示主体）", state.bidder_name),
        ("所投主型号", state.product_model),
        ("原表模板", f"{state.template_id} ({TEMPLATE_SPECS[state.template_id].name})"),
        ("导出模式", "确认版" if mode == "confirmed" else "草稿版"),
        ("总条目数", preflight["total_rows"]),
        ("已人工确认数", preflight["confirmed_rows"]),
        ("缺材料条目", len(preflight["missing"])),
        ("信息不一致条目", len(preflight["mismatch"])),
        ("待复核条目", len(preflight["needs_review"])),
        ("防照抄高危条目", len(preflight["copy_paste"])),
        ("导出预检提示", "；".join(preflight["warnings"]) or "无阻塞项，已通过门禁"),
    ]
    ws_sum.append(["字段", "内容"])
    for k, v in summary_rows:
        ws_sum.append([k, _safe_excel_cell(v)])
    for cell in ws_sum[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1E3A8A")
    ws_sum.column_dimensions["A"].width = 24
    ws_sum.column_dimensions["B"].width = 88

    # Sheet 2: Requirements & Provenance Ledger
    ws_rows = wb.create_sheet("响应与出处台账")
    headers = [
        "序号", "条款ID", "重要标记", "名称", "当前状态", "招标PDF页", "印刷页码", "OCR区域ID",
        "招标要求原文", "企业匹配事实ID", "投标响应文本", "偏差", "防照抄相似度", "检查问题", "复核人", "确认时间"
    ]
    ws_rows.append(headers)
    for cell in ws_rows[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1E3A8A")

    for r in state.rows:
        req = state.requirements[r.req_id]
        mark = ("▲实质" if r.is_mandatory else "▲核心") if r.is_triangle else ("★实质" if r.is_mandatory else "普通")
        pdf_pages = ",".join(str(p) for p in req.pdf_pages)
        printed_pages = ",".join(str(p) if p is not None else "未知" for p in req.printed_pages)
        frag_ids = ",".join(req.fragment_ids) or "未绑定"
        issues_txt = "；".join(f"[{i.code}] {i.message}" for i in r.issues)
        ws_rows.append([
            _safe_excel_cell(r.seq_no),
            _safe_excel_cell(r.req_id),
            mark,
            _safe_excel_cell(r.item_name),
            STATUS_ZH.get(r.status.value, r.status.value),
            pdf_pages,
            printed_pages,
            frag_ids,
            _safe_excel_cell(r.tender_requirement),
            ",".join(r.matched_fact_ids),
            _safe_excel_cell(r.user_response),
            _safe_excel_cell(r.deviation),
            f"{r.copy_paste_similarity:.0%}",
            _safe_excel_cell(issues_txt),
            _safe_excel_cell(r.confirmed_by or ""),
            _safe_excel_cell(r.confirmed_at or ""),
        ])
        fill_hex = STATUS_FILL.get(r.status.value)
        if fill_hex:
            ws_rows.cell(row=ws_rows.max_row, column=5).fill = PatternFill("solid", fgColor=fill_hex)
        for col_i in range(1, len(headers) + 1):
            ws_rows.cell(row=ws_rows.max_row, column=col_i).alignment = Alignment(wrap_text=True, vertical="top")

    ws_rows.freeze_panes = "A2"
    widths = [7, 12, 9, 26, 13, 11, 11, 24, 42, 18, 42, 10, 12, 42, 12, 20]
    for i, w in enumerate(widths, start=1):
        ws_rows.column_dimensions[get_column_letter(i)].width = w

    # Sheet 3: Agent Steps
    ws_steps = wb.create_sheet("Agent状态机日志")
    ws_steps.append(["时间", "阶段", "动作", "状态", "调用模型/引擎", "受影响行", "摘要"])
    for cell in ws_steps[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1E3A8A")
    for s in state.agent_steps:
        ws_steps.append([
            s.created_at,
            s.stage.value,
            s.action,
            s.status,
            s.model_used,
            ",".join(s.target_row_ids[:10]),
            _safe_excel_cell(s.summary),
        ])
    for i, w in enumerate([22, 20, 26, 12, 32, 26, 68], start=1):
        ws_steps.column_dimensions[get_column_letter(i)].width = w

    wb.save(dest)


def _export_gap_checklist_md(state: ProjectState, dest: Path, preflight: dict) -> None:
    lines = [
        f"# 待补证明材料与核验清单 — {state.name}",
        "",
        f"- 模板：`{state.template_id}`（{TEMPLATE_SPECS[state.template_id].name}）",
        f"- 总条目：{preflight['total_rows']} ｜ 已确认：{preflight['confirmed_rows']}",
        "",
        "## 待处理事项",
        "",
    ]
    open_rows = [r for r in state.rows if r.status != RowStatus.CONFIRMED]
    if not open_rows:
        lines.append("全部条目均已完成证据核验与人工确认，当前无待补件项。")
    else:
        for r in open_rows:
            lines.append(f"### {r.seq_no}. {r.req_id} — {r.item_name}（状态：{STATUS_ZH.get(r.status.value, r.status.value)}）")
            for issue in r.issues:
                lines.append(f"- **[{issue.code}]** {issue.message}")
                if issue.suggested_action:
                    lines.append(f"  - 建议动作：{issue.suggested_action}")
            if not r.issues:
                lines.append("- 已有企业资料支撑，待人工审阅后点击确认。")
            lines.append("")
    dest.write_text("\n".join(lines), encoding="utf-8")


def export_project_bundle(
    state: ProjectState,
    *,
    mode: str = "draft",
    export_root: Path | None = None,
) -> tuple[ExportRecord, Path]:
    """Export editable .docx, audit .xlsx, gap checklist .md, and sanitized audit .json."""
    if mode not in {"draft", "confirmed"}:
        raise ValueError("mode must be 'draft' or 'confirmed'")

    preflight = compute_export_preflight(state)
    if mode == "confirmed" and not preflight["can_export_confirmed"]:
        raise ValueError(
            "确认版导出门禁拦截：仍有未确认条目、高风险缺口、防照抄警报或★/实质性条款负偏离。"
            f" 详情：{'；'.join(preflight['warnings'])}"
        )

    export_id = f"exp-{uuid4().hex[:8]}"
    root = (export_root or DEFAULT_EXPORT_ROOT) / state.project_id / export_id
    root.mkdir(parents=True, exist_ok=True)

    tag = "确认版" if mode == "confirmed" else "草稿版"
    docx_name = f"{state.template_id}_技术响应表_{tag}.docx"
    xlsx_name = f"{state.template_id}_核验与出处台账_{tag}.xlsx"
    json_name = f"{state.template_id}_审计记录_{tag}.json"
    checklist_name = f"{state.template_id}_待补材料清单_{tag}.md"

    docx_path = root / docx_name
    xlsx_path = root / xlsx_name
    json_path = root / json_name
    checklist_path = root / checklist_name

    if state.template_id == "SX-F01":
        _export_docx_shaanxi_f01(state, docx_path, mode, preflight["warnings"])
    else:
        _export_docx_henan_f02(state, docx_path, mode, preflight["warnings"])

    _export_audit_xlsx(state, xlsx_path, mode, preflight)
    _export_gap_checklist_md(state, checklist_path, preflight)

    audit_payload = {
        "export_id": export_id,
        "mode": mode,
        "project_id": state.project_id,
        "name": state.name,
        "project_code": state.project_code,
        "template_id": state.template_id,
        "bidder_name": state.bidder_name,
        "product_model": state.product_model,
        "preflight": preflight,
        "docs": [d.model_dump() for d in state.docs],
        "rows": [r.model_dump() for r in state.rows],
        "agent_steps": [s.model_dump() for s in state.agent_steps],
    }
    json_path.write_text(json.dumps(audit_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    manifest = {
        docx_name: _sha256_file(docx_path),
        xlsx_name: _sha256_file(xlsx_path),
        checklist_name: _sha256_file(checklist_path),
        json_name: _sha256_file(json_path),
    }

    record = ExportRecord(
        export_id=export_id,
        mode=mode,
        template_id=state.template_id,
        docx_name=docx_name,
        xlsx_name=xlsx_name,
        json_name=json_name,
        checklist_name=checklist_name,
        sha256_manifest=manifest,
        preflight_warnings=preflight["warnings"],
    )
    return record, root
