"""Build the synthetic demo files used in the walkthrough video.

Every file is invented for the demo and carries a 【合成演示资料】 banner: the company,
report numbers, models and figures are fictional, not real qualifications.

Two sets:
  files/      a synthetic projector tender plus company files;
  files/h06/  company files for a real public tender, H06 in research/generalization/manifest.json
              (南京师范大学高性能计算平台项目（二次）, PDF page 24, the GPU workstation). The tender itself
              is not stored here; download it from the manifest link and check its sha256.

Run:  python3 demo/make_demo_files.py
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


def scanned_pdf(lines: list[str], name: str, out: Path | None = None) -> None:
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
    doc = fitz.open()
    doc.new_page(width=595, height=842).insert_image(fitz.Rect(0, 0, 595, 842), stream=pix.tobytes("png"))
    doc.save((out or OUT) / name, deflate=True, garbage=4)


def make_h06_files() -> None:
    """Company files for the H06 GPU workstation: the CPU is too slow (2.2GHz < 2.4GHz), and the memory/disk
    sheet names another model (XH-AI6000); the supplement is the same sheet for the bid model XH-AI8000."""
    out = OUT / "h06"
    out.mkdir(parents=True, exist_ok=True)
    scanned_pdf([
        "【合成演示资料】",
        "示例科技有限公司（虚构） 产品白皮书（节选）",
        "产品名称：高性能GPU工作站  型号：XH-AI8000",
        "一、处理器",
        "配置2颗处理器，主频2.2GHz，48核心，96线程。",
        "二、加速卡",
        "配置GPU 8张，单张卡显存80GB，支持8卡高效互联。",
        "单张卡FP8运算能力3958TFLOPS。",
    ], "企业_产品白皮书_扫描件.pdf", out)
    for model, name in (("XH-AI6000", "企业_内存硬盘配置说明_扫描件.pdf"), ("XH-AI8000", "补件_内存硬盘配置说明_扫描件.pdf")):
        scanned_pdf([
            "【合成演示资料】",
            "示例科技有限公司（虚构） 整机配置说明",
            f"产品名称：高性能GPU工作站  型号：{model}",
            "1. 内存：2048GB DDR5 RECC 4800MHz，内存插槽32个。",
            "2. 硬盘：NVMe 3.84TB硬盘2块（支持RAID1），",
            "   NVMe 7.68TB硬盘6块。",
        ], name, out)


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
    make_h06_files()
    print("written to", OUT)


if __name__ == "__main__":
    main()
