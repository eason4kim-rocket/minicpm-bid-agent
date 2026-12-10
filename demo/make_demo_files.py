"""Build the synthetic demo files used in the walkthrough video.

Every file is invented for the demo and carries a 【合成演示资料】 banner: the company,
report numbers, models and figures are fictional, not real qualifications.

Run:  python3 demo/make_demo_files.py   (writes into demo/files/)
"""

from pathlib import Path

import fitz  # PyMuPDF

OUT = Path(__file__).resolve().parent / "files"
FONT = "china-s"  # PyMuPDF's built-in CJK font, for the text-layer PDFs
# Scans look more like print with a proportional font; macOS ships one, other systems fall back.
SCAN_FONTFILE = "/System/Library/Fonts/STHeiti Light.ttc"


def text_pdf(lines: list[str], name: str) -> None:
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    y = 80
    for line in lines:
        page.insert_text((60, y), line, fontname=FONT, fontsize=11)
        y += 26
    doc.save(OUT / name)


def scanned_pdf(lines: list[str], name: str) -> None:
    """Render text, then keep only a 150 dpi grey image: a page with no text layer, read by OCR."""
    src = fitz.open()
    page = src.new_page(width=595, height=842)
    y = 90
    for line in lines:
        if Path(SCAN_FONTFILE).exists():
            page.insert_text((70, y), line, fontname="hei", fontfile=SCAN_FONTFILE, fontsize=12)
        else:
            page.insert_text((70, y), line, fontname=FONT, fontsize=12)
        y += 30
    pix = page.get_pixmap(dpi=150, colorspace=fitz.csGRAY)
    out = fitz.open()
    out.new_page(width=595, height=842).insert_image(fitz.Rect(0, 0, 595, 842), stream=pix.tobytes("png"))
    out.save(OUT / name, deflate=True, garbage=4)


def main() -> None:
    OUT.mkdir(exist_ok=True)
    text_pdf([
        "【合成演示资料】某学校多媒体教室设备采购项目 招标文件（节选）",
        "第五章 技术要求",
        "1、★投影机亮度不低于3600lm，须提供第三方检测报告。",
        "2、投影机对比度不低于10000:1，须提供第三方检测报告。",
        "3、▲投影机工作噪声不高于35dB，须提供第三方检测报告。",
        "4、整机质保不少于3年。",
        "5、投标人须承诺提供7×24小时售后服务响应。",
    ], "招标文件_合成.pdf")
    scanned_pdf([
        "【合成演示资料】",
        "第三方检测报告  报告编号：DEMO-2026-001",
        "委托单位：示例科技有限公司（虚构）",
        "受检产品：教学投影机  型号：XH-TY-V3.0",
        "检测项目及结果：",
        "1. 投影机亮度实测值为3450lm。",
        "2. 投影机对比度实测值为12000:1。",
        "检测结论：所检项目符合委托要求。",
    ], "企业_亮度对比度检测报告_扫描件.pdf")
    scanned_pdf([
        "【合成演示资料】",
        "第三方检测报告  报告编号：DEMO-2026-002",
        "受检产品：教学投影机  型号：XH-TY-V2.0",
        "检测项目及结果：",
        "1. 投影机工作噪声实测值为32dB。",
        "检测结论：所检项目符合委托要求。",
    ], "企业_噪声检测报告_扫描件.pdf")
    text_pdf([
        "【合成演示资料】示例科技有限公司 服务承诺函",
        "我公司承诺所投投影机整机质保3年。",
        "我公司承诺提供7×24小时售后服务响应。",
    ], "企业_服务承诺函_合成.pdf")
    scanned_pdf([
        "【合成演示资料】",
        "第三方检测报告  报告编号：DEMO-2026-003",
        "受检产品：教学投影机  型号：XH-TY-V3.0",
        "检测项目及结果：",
        "1. 投影机工作噪声实测值为31dB。",
        "检测结论：所检项目符合委托要求。",
    ], "补件_噪声检测报告V3_扫描件.pdf")
    print("written to", OUT)


if __name__ == "__main__":
    main()
