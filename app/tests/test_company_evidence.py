"""Company evidence: every page read (scans and photos through MiniCPM-OCR), every fact located."""

from __future__ import annotations

import io
import sys
import unicodedata
from pathlib import Path

import fitz
from fastapi.testclient import TestClient
from PIL import Image

APP_SRC = Path(__file__).resolve().parents[1] / "src"
if str(APP_SRC) not in sys.path:
    sys.path.insert(0, str(APP_SRC))

from bid_agent.agent import BidAgentOrchestrator  # noqa: E402
from bid_agent.company_docs import Passage, read_company_document, render_company_page_png, retrieve_passages  # noqa: E402
from bid_agent.models import RequirementItem  # noqa: E402
from bid_agent.server import create_app  # noqa: E402
from bid_agent.storage import ProjectStore  # noqa: E402

CLAUSE = "1、★所投设备须提供权威第三方检测机构出具的整机防护等级检测报告，防护等级不低于IP65。"
REPORT_TEXT = "检测报告：受检设备型号XH-YB-V2.0，整机防护等级检测结果为IP65，检测结论合格。"


class FakeOcr:
    """A local OCR service that reads every region as the same text."""

    def __init__(self, text: str, online: bool = True):
        self.text = text
        self.online = online
        self.calls = 0

    def health_status(self):
        return {"ocr": {"online": self.online}, "llm": {"online": False}}

    def ocr_recognize(self, image_png: bytes, prompt: str = "Text Recognition:", *, max_tokens: int = 2048):
        self.calls += 1
        return self.text, "stop"


def _raster(lines: list[str]) -> bytes:
    """A PNG picture of some text (one block of ink)."""
    doc = fitz.open()
    page = doc.new_page(width=595, height=300)
    for i, line in enumerate(lines):
        page.insert_text((60, 80 + i * 18), line, fontname="china-s", fontsize=11)
    return page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False).tobytes("png")


def _company_pdf(text_lines: list[str], scanned_lines: list[str] | None = None) -> bytes:
    """Page 1 has a text layer; page 2 (optional) is an image-only scan."""
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    for i, line in enumerate(text_lines):
        page.insert_text((60, 100 + i * 16), line, fontname="china-s", fontsize=11)
    if scanned_lines:
        scan = doc.new_page(width=595, height=842)
        scan.insert_image(fitz.Rect(0, 0, 595, 300), stream=_raster(scanned_lines))
        assert not scan.get_text().strip()
    return doc.tobytes()


def _tender(tmp_path: Path, clause: str = CLAUSE) -> bytes:
    doc = fitz.open()
    doc.new_page(width=595, height=842).insert_text((75, 100), clause, fontname="china-s", fontsize=10)
    path = tmp_path / "t.pdf"
    doc.save(path)
    return path.read_bytes()


def _orch(tmp_path: Path, ocr: FakeOcr | None = None) -> BidAgentOrchestrator:
    orch = BidAgentOrchestrator(store=ProjectStore(db_path=tmp_path / "db.sqlite3"), upload_root=tmp_path / "up")
    if ocr is not None:
        orch.gateway.health_status = ocr.health_status  # type: ignore[method-assign]
        orch.gateway.ocr_recognize = ocr.ocr_recognize  # type: ignore[method-assign]
    return orch


def _red_pixels(png: bytes) -> int:
    im = Image.open(io.BytesIO(png)).convert("RGB")
    return sum(1 for px in im.getdata() if px[0] > 180 and px[1] < 90 and px[2] < 90)


def test_scanned_report_page_is_read_by_ocr_and_its_wrong_model_is_caught(tmp_path: Path):
    ocr = FakeOcr(REPORT_TEXT)
    company = _company_pdf(["目录：一、公司简介；二、产品检测报告（见下页扫描件）。"], ["检测报告 XH-YB-V2.0 IP65"])
    state = _orch(tmp_path, ocr).create_project_from_upload(
        tender_filename="t.pdf",
        tender_bytes=_tender(tmp_path),
        company_files=[("检测报告.pdf", company)],
        product_model="XH-YB-V3.2",
    )
    facts = [f for f in state.facts.values() if f.source_kind == "ocr"]
    assert facts, "the scanned page must be read, not skipped"
    fact = facts[0]
    assert fact.source_page == 2 and fact.source_bbox and len(fact.source_bbox) == 4
    assert fact.evidence_page_hint == "第2页（MiniCPM-OCR 识别）"
    assert "XH-YB-V2.0" in fact.raw_excerpt and fact.product_model == "XH-YB-V2.0"
    (row,) = state.rows
    assert "PRODUCT_MODEL_MISMATCH" in {i.code for i in row.issues} or row.status.value == "mismatch"
    step = next(s for s in state.agent_steps if s.action == "ingest_uploaded_company_docs")
    assert "MiniCPM-OCR" in step.summary
    assert step.details["company_docs"][0]["ocr_pages"] == [2]
    doc = next(d for d in state.docs if d.role == "company_doc")
    assert doc.page_count == 2 and doc.stored_name
    stored = (tmp_path / "up" / state.project_id / doc.stored_name).read_bytes()
    assert _red_pixels(render_company_page_png(doc.stored_name, stored, 2, fact.source_bbox)) > 0


def test_photo_of_a_report_is_read_by_ocr(tmp_path: Path):
    ocr = FakeOcr(REPORT_TEXT)
    reading = read_company_document("报告照片.jpg", _raster(["检测报告 XH-YB-V2.0 IP65"]), doc_id="d1", gateway=ocr)
    assert ocr.calls >= 1
    assert reading.page_count == 1 and reading.ocr_pages == [1]
    assert [p.page for p in reading.passages] == [1]
    assert reading.passages[0].source == "ocr"
    assert reading.passages[0].text == unicodedata.normalize("NFKC", REPORT_TEXT)  # OCR text is NFKC-normalized


def test_scanned_pages_without_ocr_service_are_reported_not_silently_dropped():
    warnings: list[str] = []
    company = _company_pdf(["目录：一、公司简介；二、产品检测报告（见下页扫描件）。"], ["检测报告 XH-YB-V2.0 IP65"])
    reading = read_company_document(
        "检测报告.pdf", company, doc_id="d1", gateway=FakeOcr("", online=False), warnings=warnings
    )
    assert reading.unread_pages == [2]
    assert {p.page for p in reading.passages} == {1}
    assert warnings and "未读取" in warnings[0] and "MiniCPM-OCR" in warnings[0]


def test_ocr_doubt_in_company_evidence_sends_the_row_to_review(tmp_path: Path):
    doubtful = "检测报告：受检设备型号XH-YB-V3.2，整机防护等级检测结果为IP65，光效≥121m/w，检测结论合格。"
    state = _orch(tmp_path, FakeOcr(doubtful)).create_project_from_upload(
        tender_filename="t.pdf",
        tender_bytes=_tender(tmp_path),
        company_files=[("报告.png", _raster(["检测报告 XH-YB-V3.2 IP65"]))],
        product_model="XH-YB-V3.2",
    )
    (row,) = state.rows
    fact = state.facts[row.matched_fact_ids[-1]]
    assert fact.ocr_warnings
    assert "COMPANY_OCR_WARNING" in {i.code for i in row.issues}
    assert row.status.value != "supported"


def _req(rid: str, title: str, text: str) -> RequirementItem:
    return RequirementItem(req_id=rid, source_id="s", title=title, raw_text=text)


def test_retrieval_reads_the_whole_file_and_keeps_the_closest_three():
    reqs = {
        "UP-R001": _req("UP-R001", "投影机亮度", "★投影机亮度不低于3600流明，提供检测报告。"),
        "UP-R002": _req("UP-R002", "售后服务", "投标人须提供7×24小时售后服务响应承诺。"),
    }
    filler = [f"第{i}部分：公司简介与组织架构说明，包括部门设置与人员规模介绍。" for i in range(150)]
    assert sum(len(t) for t in filler) > 4000
    near = [
        "所投投影机亮度实测3800流明，检测报告编号No-2025001。",
        "投影机亮度检测：3700流明，满足要求。",
        "亮度不低于3600流明的投影机检测报告附后。",
        "投影机外观颜色为白色，亮度可调。",
    ]
    passages = [Passage(index=i, text=t) for i, t in enumerate([*filler, *near, "我公司承诺满足招标文件全部要求。"])]
    hits = retrieve_passages(reqs, passages)
    r1 = hits["UP-R001"]
    assert 1 <= len(r1) <= 3
    assert all(p.index >= len(filler) for _, p in r1), "the closest passages sit after the first 4000 chars"
    assert [s for s, _ in r1] == sorted((s for s, _ in r1), reverse=True)
    assert "UP-R002" not in hits, "a generic commitment is not evidence for a specific clause"


def test_open_original_page_endpoint_and_wrapped_sentence(tmp_path: Path):
    app = create_app(
        store=ProjectStore(db_path=tmp_path / "s.sqlite3"),
        export_root=tmp_path / "exp",
        upload_root=tmp_path / "up",
    )
    client = TestClient(app)
    company = _company_pdf(["公司简介：本公司成立于2010年。", "所投设备型号XH-YB-V3.2，整机防护等级检测", "报告结论：防护等级为IP65，检测结论合格。"])
    res = client.post(
        "/api/projects/upload",
        data={"product_model": "XH-YB-V3.2", "use_ocr": "false"},
        files=[
            ("tender_file", ("t.pdf", _tender(tmp_path), "application/pdf")),
            ("company_files", ("资料.pdf", company, "application/pdf")),
        ],
    )
    assert res.status_code == 200, res.text
    proj = res.json()["project"]
    facts = [f for f in proj["facts"].values() if f["source_page"] == 1]
    assert facts
    best = max(facts, key=lambda f: f["retrieval_score"])
    assert "整机防护等级检测报告结论" in best["raw_excerpt"], "a sentence wrapped over two lines stays one passage"
    page = client.get(f"/api/projects/{proj['project_id']}/facts/{best['fact_id']}/page.png")
    assert page.status_code == 200 and page.headers["content-type"] == "image/png"
    assert _red_pixels(page.content) > 0
    assert best["source_bbox"][3] - best["source_bbox"][1] < 40, "the box frames the cited lines, not the whole page"
    missing = client.get(f"/api/projects/{proj['project_id']}/facts/nope/page.png")
    assert missing.status_code == 404


def test_scan_with_a_short_stamped_text_layer_still_goes_to_ocr():
    ocr = FakeOcr(REPORT_TEXT)
    pdf = fitz.open()
    page = pdf.new_page(width=595, height=842)
    page.insert_image(page.rect, stream=_raster(["检测报告 XH-YB-V2.0 IP65"]), keep_proportion=False)
    page.insert_text((40, 830), "扫描全能王 创建于2025年3月1日 某某检测中心存档", fontname="china-s", fontsize=9)
    reading = read_company_document("报告.pdf", pdf.tobytes(), doc_id="d", gateway=ocr)
    assert reading.ocr_pages == [1], "a scanner stamp over a full-page image must not hide the scan"


def test_supplement_outranks_the_evidence_it_corrects(tmp_path: Path):
    orch = _orch(tmp_path)
    company = _company_pdf(["检测报告：受检设备型号XH-YB-V2.0，整机防护等级检测结果为IP65，检测结论合格，报告编号A-1。"])
    state = orch.create_project_from_upload(
        tender_filename="t.pdf",
        tender_bytes=_tender(tmp_path),
        company_files=[("资料.pdf", company)],
        product_model="XH-YB-V3.2",
        use_ocr=False,
    )
    (row,) = state.rows
    assert "PRODUCT_MODEL_MISMATCH" in {i.code for i in row.issues}
    res = orch.apply_supplement(
        state.project_id,
        filename="补件.txt",
        file_bytes="补充：所投设备型号XH-YB-V3.2的防护等级检测报告，结果IP65。".encode(),
        use_ocr=False,
    )
    state = res["state"]
    (row,) = state.rows
    primary = state.facts[row.matched_fact_ids[-1]]
    assert primary.doc_name == "补件.txt", "the newer supplement is the primary evidence, whatever its retrieval score"
    assert "PRODUCT_MODEL_MISMATCH" not in {i.code for i in row.issues}


def test_photo_supplement_without_ocr_says_why_nothing_was_read(tmp_path: Path):
    orch = _orch(tmp_path, FakeOcr("", online=False))
    state = orch.create_project_from_upload(
        tender_filename="t.pdf", tender_bytes=_tender(tmp_path), product_model="XH-YB-V3.2", use_ocr=False
    )
    try:
        orch.apply_supplement(state.project_id, filename="报告.jpg", file_bytes=_raster(["检测报告 IP65"]))
    except ValueError as exc:
        assert "MiniCPM-OCR" in str(exc)
    else:
        raise AssertionError("expected a ValueError")


def test_a_passage_naming_one_clause_is_not_evidence_for_another():
    reqs = {
        "UP-R001": _req("UP-R001", "投影机亮度", "★投影机亮度不低于3600流明，提供检测报告。"),
        "UP-R002": _req("UP-R002", "投影机对比度", "★投影机对比度不低于3000:1，提供检测报告。"),
    }
    passages = [Passage(index=0, text="针对UP-R001：投影机亮度检测报告，实测3800流明。")]
    hits = retrieve_passages(reqs, passages)
    assert "UP-R001" in hits and "UP-R002" not in hits


def test_a_neighbouring_line_about_another_product_is_not_a_model_mismatch(tmp_path: Path):
    company = _company_pdf(
        [
            "所投设备型号XH-YB-V3.2，整机防护等级检测报告结论：防护等级为IP65，检测结论合格。",
            "XH-YB-V1.0型设备整机防护等级不低于IP54。",
        ]
    )
    state = _orch(tmp_path).create_project_from_upload(
        tender_filename="t.pdf",
        tender_bytes=_tender(tmp_path),
        company_files=[("资料.pdf", company)],
        product_model="XH-YB-V3.2",
        use_ocr=False,
    )
    (row,) = state.rows
    assert len(row.matched_fact_ids) == 2
    assert "PRODUCT_MODEL_MISMATCH" not in {i.code for i in row.issues}
