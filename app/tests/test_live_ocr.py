"""Live MiniCPM-OCR loop: segmentation, re-read on suspicion, escalation to the human gate."""

from __future__ import annotations

from pathlib import Path
import sys
from typing import Optional

import fitz
from PIL import Image, ImageDraw

APP_SRC = Path(__file__).resolve().parents[1] / "src"
if str(APP_SRC) not in sys.path:
    sys.path.insert(0, str(APP_SRC))

from bid_agent.agent import BidAgentOrchestrator
from bid_agent.live_ocr import assess_recognition, recognize_scanned_pages, segment_page
from bid_agent.models import SourceStatus
from bid_agent.storage import ProjectStore

CLAUSES = [
    "1、★投影机亮度不低于3600流明，光效≥12lm/w，提供检测报告。",
    "2、▲整机质保不少于36个月，免费维护36个月。",
    "3、投标产品须支持HDMI与网络双输入，响应时间不大于2秒。",
]


def _scanned_pdf(path: Path, clauses: list[str], page_label: str = "第 1页 共 1页") -> Path:
    """Render text to a raster and wrap it in an image-only PDF (no text layer)."""
    src = fitz.open()
    page = src.new_page(width=595, height=842)
    for i, clause in enumerate(clauses):
        page.insert_text((60, 120 + i * 60), clause, fontname="china-s", fontsize=11)
    page.insert_text((260, 800), page_label, fontname="china-s", fontsize=9)
    pix = page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
    out = fitz.open()
    img_page = out.new_page(width=595, height=842)
    img_page.insert_image(img_page.rect, stream=pix.tobytes("png"))
    out.save(path)
    assert not out[0].get_text().strip()
    return path


class ScriptedOcr:
    """Answers each region in reading order; a suspicious first read is followed by its re-read."""

    def __init__(self, script: list[tuple[Optional[str], Optional[str]]]):
        self.script = list(script)
        self.calls: list[tuple[int, str]] = []
        self._pending_reread: Optional[str] = None
        self._idx = 0

    def ocr_recognize(self, image_png: bytes, prompt: str = "Text Recognition:", *, max_tokens: int = 2048):
        width = Image.open(__import__("io").BytesIO(image_png)).width
        self.calls.append((width, prompt))
        if self._pending_reread is not None:
            text, self._pending_reread = self._pending_reread, None
            return (text, "stop")
        first, reread = self.script[self._idx] if self._idx < len(self.script) else ("", "")
        self._idx += 1
        if first is None:
            return (None, "error(ConnectionError: refused)")
        if assess_recognition(first, "stop"):
            self._pending_reread = reread
        return (first, "stop")


def test_segment_page_separates_blocks_and_detects_ruled_table():
    img = Image.new("L", (1000, 1400), 255)
    d = ImageDraw.Draw(img)
    for i in range(3):  # three text lines close together = one block; glyphs leave gaps
        for x in range(100, 700, 20):
            d.rectangle((x, 100 + i * 24, x + 12, 112 + i * 24), fill=0)
    for y in (400, 460, 520, 580):  # ruled table
        d.line((80, y, 920, y), fill=0, width=2)
    for x in (80, 500, 920):
        d.line((x, 400, x, 580), fill=0, width=2)
    d.rectangle((460, 1300, 540, 1312), fill=0)  # page number

    regions = segment_page(img)
    assert [r.label for r in regions] == ["text", "table", "text"]
    assert regions[0].y0 < 100 and regions[0].y1 > 160
    assert regions[1].y0 <= 400 and regions[1].y1 >= 580
    assert regions[2].y0 > 1280


def test_assess_recognition_flags_unit_confusion_and_repetition():
    assert assess_recognition("光效≥121m/w", "stop")
    assert assess_recognition("的的的的的的的的的的的的", "stop")
    assert assess_recognition("abc", "length")
    assert assess_recognition("", "stop")
    assert assess_recognition(None, "error(x)")
    assert not assess_recognition("光效≥12lm/w", "stop")


def test_reread_resolves_suspicious_first_reading(tmp_path: Path):
    pdf = _scanned_pdf(tmp_path / "scan.pdf", CLAUSES)
    gw = ScriptedOcr(
        [
            ("1、★投影机亮度不低于3600流明，光效≥121m/w，提供检测报告。", CLAUSES[0]),
            (CLAUSES[1], None),
            (CLAUSES[2], None),
            ("第 1页 共 1页", None),
        ]
    )
    frags, report = recognize_scanned_pages(pdf, [1], doc_id="d", source_id="s", gateway=gw)

    assert report.pages == [1] and report.regions == 4
    assert (report.reread, report.resolved, report.escalated, report.failed) == (1, 1, 0, 0)
    # The re-read is rendered at twice the resolution of the first read.
    assert gw.calls[1][0] >= gw.calls[0][0] * 1.9
    first = frags["s:p001:r000"]
    assert "≥12lm/w" in first.normalized_text and not first.ocr_warnings
    assert any("单行放大" in n and "121m/w" in n for n in first.normalization_notes)
    assert all(f.printed_page == 1 for f in frags.values())
    assert frags["s:p001:r003"].label == "number"
    x0, y0, x1, y1 = first.bbox
    assert 0 <= x0 < x1 <= 595 and 0 <= y0 < y1 <= 842


def test_persisting_suspicion_escalates_to_human_review(tmp_path: Path):
    pdf = _scanned_pdf(tmp_path / "scan.pdf", CLAUSES)
    bad = "1、★投影机亮度不低于3600流明，光效≥121m/w，提供检测报告。"
    gw = ScriptedOcr([(bad, bad), (CLAUSES[1], None), (CLAUSES[2], None), ("第 1页 共 1页", None)])
    frags, report = recognize_scanned_pages(pdf, [1], doc_id="d", source_id="s", gateway=gw)

    assert (report.reread, report.resolved, report.escalated) == (1, 0, 1)
    warn = frags["s:p001:r000"].ocr_warnings
    assert warn and any("转人工核对原件" in w for w in warn)
    assert report.events[0]["action"] == "escalated"
    # The doubtful line's box is kept (page points) so the evidence crop can frame that line only.
    frag = frags["s:p001:r000"]
    assert frag.ocr_warning_lines and len(frag.ocr_warning_line_bboxes) == 1
    lx0, ly0, lx1, ly1 = frag.ocr_warning_line_bboxes[0]
    fx0, fy0, fx1, fy1 = frag.bbox
    assert fx0 - 1 <= lx0 < lx1 <= fx1 + 1 and fy0 - 1 <= ly0 < ly1 <= fy1 + 1
    assert ly0 <= 112 and ly1 >= 120 and ly1 - ly0 < 30  # baseline at y=120, 11pt font
    assert report.events[0]["line_bbox"] == frag.ocr_warning_line_bboxes[0]


def test_service_failure_aborts_page_instead_of_partial_result(tmp_path: Path):
    pdf = _scanned_pdf(tmp_path / "scan.pdf", CLAUSES)
    gw = ScriptedOcr([(None, None), (None, None), (CLAUSES[2], None)])
    frags, report = recognize_scanned_pages(pdf, [1], doc_id="d", source_id="s", gateway=gw)

    assert frags == {}
    assert report.pages == [] and report.skipped_pages == [1]
    assert len(gw.calls) == 2


def _orchestrator_with_ocr(tmp_path: Path, gw: Optional[ScriptedOcr], online: bool):
    orch = BidAgentOrchestrator(
        store=ProjectStore(db_path=tmp_path / "ocr.sqlite3"),
        upload_root=tmp_path / "uploads",
    )
    real_health = orch.gateway.health_status

    def health():
        h = real_health()
        h["ocr"]["online"] = online
        return h

    orch.gateway.health_status = health  # type: ignore[method-assign]
    if gw is not None:
        orch.gateway.ocr_recognize = gw.ocr_recognize  # type: ignore[method-assign]
    return orch


def test_upload_scanned_pdf_runs_live_ocr_and_gates_escalations(tmp_path: Path):
    pdf = _scanned_pdf(tmp_path / "scan.pdf", CLAUSES)
    bad = "1、★投影机亮度不低于3600流明，光效≥121m/w，提供检测报告。"
    gw = ScriptedOcr([(bad, bad), (CLAUSES[1], None), (CLAUSES[2], None), ("第 1页 共 1页", None)])
    orch = _orchestrator_with_ocr(tmp_path, gw, online=True)

    state = orch.create_project_from_upload(tender_filename="scan.pdf", tender_bytes=pdf.read_bytes())

    reqs = list(state.requirements.values())
    assert len(reqs) == 3
    assert reqs[0].source_status == SourceStatus.OCR_WARNING
    assert all(r.source_status == SourceStatus.BOUND for r in reqs[1:])
    assert reqs[1].is_triangle and reqs[1].numeric_spec["value"] == 36
    assert all(state.fragments[r.fragment_ids[0]].bbox for r in reqs)
    assert not any(f.label == "scanned_page" for f in state.fragments.values())
    step = next(s for s in state.agent_steps if s.action == "minicpm_ocr_live_recognition")
    assert step.status == "waiting_user"
    assert step.details["escalated_to_review"] == 1
    # Only the gated clause carries the doubtful-line box; the crop draws it.
    assert len(reqs[0].ocr_highlight_bbox) == 4 and not reqs[1].ocr_highlight_bbox
    from bid_agent.ocr_index import render_fragment_crop_png

    frag = state.fragments[reqs[0].fragment_ids[0]]
    src = tmp_path / "uploads" / state.project_id / state.uploaded_tender_filename
    plain = Image.open(__import__("io").BytesIO(render_fragment_crop_png(frag, pdf_path_override=src)))
    lined = Image.open(
        __import__("io").BytesIO(
            render_fragment_crop_png(frag, pdf_path_override=src, highlight_bbox=reqs[0].ocr_highlight_bbox)
        )
    )
    red = lambda im: sum(1 for px in im.convert("RGB").getdata() if px[0] > 200 and px[1] < 80 and px[2] < 80)
    assert red(lined) > 0 and lined.tobytes() != plain.tobytes()


def test_upload_scanned_pdf_without_ocr_service_keeps_placeholder(tmp_path: Path):
    pdf = _scanned_pdf(tmp_path / "scan.pdf", CLAUSES)
    orch = _orchestrator_with_ocr(tmp_path, None, online=False)
    state = orch.create_project_from_upload(tender_filename="scan.pdf", tender_bytes=pdf.read_bytes())
    reqs = list(state.requirements.values())
    assert len(reqs) == 1 and reqs[0].category == "扫描页待解析"
    assert reqs[0].source_status == SourceStatus.OCR_WARNING
    assert not any(s.action == "minicpm_ocr_live_recognition" for s in state.agent_steps)


def test_otsl_table_becomes_one_clause_per_requirement():
    from bid_agent.ingestion import extract_requirements_from_uploaded_fragments
    from bid_agent.models import DocumentFragment
    from bid_agent.ocr_index import normalize_ocr_text

    raw = (
        "<otsl><ecel><ecel><fcel>10. 软件应为单机安装版本，在无网情况下能正常使用。<ecel><nl>"
        "<fcel>4<fcel>激光投影仪<fcel>1、★投影技术:3LCD(0.63 英寸);\n2、★亮度:≥3400 流明;\n"
        "3、▲物理分辨率:1024×768;<ecel><nl></otsl>"
    )
    norm, notes, _ = normalize_ocr_text(raw)
    assert "<" not in norm and any("OTSL" in n for n in notes)
    assert "4 | 激光投影仪" in norm.splitlines()

    frag = DocumentFragment(
        fragment_id="s:p001:r001", doc_id="d", source_id="s", pdf_page=1, region_id="r001",
        label="table", bbox=[0, 0, 10, 10], image_width=595, image_height=842,
        raw_text=raw, normalized_text=norm,
    )
    reqs = list(extract_requirements_from_uploaded_fragments({frag.fragment_id: frag}, source_id="s").values())
    texts = [r.raw_text for r in reqs]
    assert texts[0].startswith("10.") and "激光投影仪" not in texts[0]
    assert [t[:2] for t in texts[1:]] == ["1、", "2、", "3、"]
    assert reqs[3].is_triangle
    # A localized OCR doubt gates only the clause that holds the doubtful line.
    frag.ocr_warnings = ["疑似单位字符识别错误"]
    frag.ocr_warning_lines = ["2、★亮度:≥3400 流明;"]
    reqs = list(extract_requirements_from_uploaded_fragments({frag.fragment_id: frag}, source_id="s").values())
    assert [r.source_status for r in reqs] == [
        SourceStatus.BOUND, SourceStatus.BOUND, SourceStatus.OCR_WARNING, SourceStatus.BOUND
    ]
    # Without line scope the whole region stays gated.
    frag.ocr_warning_lines = []
    reqs = list(extract_requirements_from_uploaded_fragments({frag.fragment_id: frag}, source_id="s").values())
    assert all(r.source_status == SourceStatus.OCR_WARNING for r in reqs)


def test_crop_endpoint_frames_doubtful_line_only_for_its_own_fragment(tmp_path: Path):
    from fastapi.testclient import TestClient

    from bid_agent.server import create_app

    pdf = _scanned_pdf(tmp_path / "scan.pdf", CLAUSES)
    bad = "1、★投影机亮度不低于3600流明，光效≥121m/w，提供检测报告。"
    gw = ScriptedOcr([(bad, bad), (CLAUSES[1], None), (CLAUSES[2], None), ("第 1页 共 1页", None)])
    orch = _orchestrator_with_ocr(tmp_path, gw, online=True)
    state = orch.create_project_from_upload(tender_filename="scan.pdf", tender_bytes=pdf.read_bytes())
    reqs = list(state.requirements.values())
    doubt, clean = reqs[0], reqs[1]
    assert doubt.ocr_highlight_bbox and doubt.fragment_ids[0] != clean.fragment_ids[0]

    client = TestClient(create_app(store=orch.store, upload_root=tmp_path / "uploads"))
    base = f"/api/projects/{state.project_id}/fragments"

    def crop(frag_id: str, req_id: Optional[str] = None) -> bytes:
        r = client.get(f"{base}/{frag_id}/crop.png", params={"req_id": req_id} if req_id else None)
        assert r.status_code == 200 and r.headers["content-type"] == "image/png"
        return r.content

    plain = crop(doubt.fragment_ids[0])
    assert crop(doubt.fragment_ids[0], doubt.req_id) != plain
    # Unknown requirement or one bound to another fragment: plain region crop, no foreign line box.
    assert crop(doubt.fragment_ids[0], "UP-R999") == plain
    other = clean.fragment_ids[0]
    assert crop(other, doubt.req_id) == crop(other)
