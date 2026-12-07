"""M0 synthetic enterprise corpus & supplement packs.

All company documents, product models, and qualification materials in this module are
explicitly synthetic demonstration data created solely to verify the tender-response
evidence pipeline. None represent real companies or real qualifications.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from .models import CompanyFact, DocumentRecord, TemplateSpec

SYNTHETIC_BIDDER_NAME = "【合成演示】星河医智科技有限公司"
SYNTHETIC_PRODUCT_NAME = "星河医保智能管理平台"
SYNTHETIC_PRODUCT_MODEL = "XH-YB-V3.2"

# Core 9 Henan clauses covering all M0–M3 acceptance criteria:
# supported, missing_material (tech + 4-piece performance), mismatch (model + affiliate + warranty<36m),
# needs_review (ambiguous WeChat condition), warranty 36m vs 6yr separation.
HN_CORE_DEMO_REQ_IDS = [
    "HN-T001",
    "HN-T013",
    "HN-T024",
    "HN-T047",
    "HN-T049",
    "HN-R050",
    "HN-R042",
    "HN-R040",
    "HN-R039",
]

# Shaanxi regression subset (including SX-T177 with known OCR l/1 warning `≥12lm/w` -> `≥121m/w`).
SX_REGRESSION_REQ_IDS = [
    "SX-T001",
    "SX-T002",
    "SX-T003",
    "SX-T177",
    "SX-T205",
    "SX-T247",
]

TEMPLATE_SPECS: dict[str, TemplateSpec] = {
    "HN-F02": TemplateSpec(
        template_id="HN-F02",
        source_id="henan-software",
        name="（二）技术偏差表",
        pdf_pages=[51],
        printed_pages=[51],
        columns=[
            "序号",
            "名称",
            "技术参数及要求/招标技术要求",
            "技术参数及要求/投标技术指标",
            "对招标文件偏差",
            "偏差说明",
        ],
        notes=(
            "注：投标人应按招标文件中的采购项目产品技术标准与要求，根据投报产品进行相应响应，"
            "投标人必须根据所投产品的实际情况如实填写，照抄、复制招标文件主要技术指标要求的按无效投标处理。"
            "偏差情况填写“负偏差”或“正偏差”或“无偏差”。"
            "投标人保证：除商务和技术偏差表列出的偏差外，投标人响应招标文件的全部要求，"
            "投标人须在投标文件中提供相关承诺，格式自拟，否则投标将被否决。"
        ),
    ),
    "SX-F01": TemplateSpec(
        template_id="SX-F01",
        source_id="shaanxi-equipment",
        name="三、技术指标偏离表",
        pdf_pages=[97, 98],
        printed_pages=[95, 96],
        columns=[
            "序号",
            "产品名称",
            "型号",
            "招标文件技术参数需求",
            "投标文件技术参数响应情况",
            "偏离情况",
            "偏离说明",
            "佐证资料说明（如有）",
        ],
        notes=(
            "注：1、技术指标偏离表应按照招标文件第四章“采购清单”要求，内容及顺序★参数和▲标逐条响应；"
            "2、“偏离情况”填写要求为优于招标文件要求的填“正偏离”，与招标文件要求完全一致的填“响应”，不满足填“负偏离”；"
            "3、佐证材料说明（如有）应按所提交的技术指标佐证资料逐项填写。"
        ),
    ),
}


def _sha256_obj(obj: Any) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def build_initial_henan_corpus(include_bulk_85: bool = False) -> tuple[list[DocumentRecord], list[CompanyFact]]:
    """Build clearly labeled synthetic company documents & extracted facts for Henan sample."""
    doc_spec = DocumentRecord(
        doc_id="doc-company-spec-v1",
        role="company_doc",
        name="【合成】星河医保智能管理平台XH-YB-V3.2产品白皮书_v1.json",
        version=1,
        is_synthetic=True,
        page_count=18,
        summary="合成企业产品参数说明书（故意包含缺件、旧型号V2.0混入、微信条件不明确与24个月默认质保）",
    )
    doc_qual = DocumentRecord(
        doc_id="doc-company-qual-v1",
        role="company_doc",
        name="【合成】企业业绩与软件著作权证明材料包_v1.json",
        version=1,
        is_synthetic=True,
        page_count=12,
        summary="合成资质与业绩材料（含关联公司软著主体不一致、业绩缺验收报告与发票查验结果）",
    )

    facts: list[CompanyFact] = [
        # 1. HN-T001: Supported (with concrete non-copy-pasted product description)
        CompanyFact(
            fact_id="FACT-HN-001",
            doc_id=doc_spec.doc_id,
            doc_name=doc_spec.name,
            doc_version=1,
            actor_role="bidder",
            actor_name=SYNTHETIC_BIDDER_NAME,
            product_name=SYNTHETIC_PRODUCT_NAME,
            product_model=SYNTHETIC_PRODUCT_MODEL,
            target_req_ids=["HN-T001"],
            capability_tags=["门诊费用统计", "多维筛选", "报表导出"],
            summary="XH-YB-V3.2 内置门诊医保费用分析引擎，支持按险种、院区/机构、临床科室、接诊医师及结算日期多维钻取并导出明细报表。",
            actual_response_spec=(
                "所投星河医保智能管理平台（XH-YB-V3.2）提供“门诊费用多维分析”模块，"
                "内置居民/职工/异地等险种口径、门诊结算与发生日期双维度切换，可按院区、科室、医师、"
                "费用类别实时汇总门诊总费用与占比，支持导出Excel及PDF台账（见产品白皮书第4页截图）。"
            ),
            scope="门诊医保费用统计",
            evidence_page_hint="产品白皮书v1 第4页 §2.1",
            raw_excerpt="【合成白皮书 p.4】2.1 门诊费用多维分析：支持按险种类别、机构、科室、开单医师及日期区间交叉筛选门诊各项费用，内置标准报表模板。",
            is_synthetic=True,
        ),
        # 2. HN-T013 (▲): Intentionally MISSING in v1 -> triggers missing_material!
        # 3. HN-T024 (▲): Model MISMATCH (V2.0 instead of V3.2) + 6 months < 12 months!
        CompanyFact(
            fact_id="FACT-HN-024",
            doc_id=doc_spec.doc_id,
            doc_name=doc_spec.name,
            doc_version=1,
            actor_role="bidder",
            actor_name=SYNTHETIC_BIDDER_NAME,
            product_name=SYNTHETIC_PRODUCT_NAME,
            product_model="XH-YB-V2.0",  # MISMATCH with bid model XH-YB-V3.2!
            target_req_ids=["HN-T024"],
            capability_tags=["指标预测", "趋势分析"],
            summary="旧版 XH-YB-V2.0 产品彩页仅记录支持未来6期时间序列趋势预测，且型号与本次所投 XH-YB-V3.2 不一致。",
            actual_response_spec=(
                "当前归档资料为旧型号 XH-YB-V2.0 说明，仅提供近6个月历史趋势外推预测，尚未提供所投型号 XH-YB-V3.2 的12期长期预测证明。"
            ),
            metric_value=6,
            metric_unit="months",
            scope="旧版本预测模块",
            evidence_page_hint="旧版产品彩页(V2.0) 第9页",
            raw_excerpt="【合成旧版彩页 p.9】XH-YB-V2.0 指标趋势模块支持基于历史序列预测未来6个月基金与门诊收入变化趋势。",
            is_synthetic=True,
        ),
        # 4. HN-T047 (▲): Supported (used to verify untouched confirmation survives supplement recheck!)
        CompanyFact(
            fact_id="FACT-HN-047",
            doc_id=doc_spec.doc_id,
            doc_name=doc_spec.name,
            doc_version=1,
            actor_role="bidder",
            actor_name=SYNTHETIC_BIDDER_NAME,
            product_name=SYNTHETIC_PRODUCT_NAME,
            product_model=SYNTHETIC_PRODUCT_MODEL,
            target_req_ids=["HN-T047"],
            capability_tags=["拒付答辩分配", "任务流转"],
            summary="XH-YB-V3.2 拒付管理模块可根据HIS开立医嘱医师工号自动分派答辩工单，并支持医保办管理员手动改派答辩小组或责任医师。",
            actual_response_spec=(
                "星河医保智能管理平台（XH-YB-V3.2）内置“智能拒付分派中心”，通过对接HIS医嘱医师工号自动生成"
                "对应答辩任务单；当遇会诊/转科导致默认医师与实际不符时，支持人工调整答辩医师组及经办医师并留痕（见产品白皮书第13页）。"
            ),
            scope="拒付答辩分配",
            evidence_page_hint="产品白皮书v1 第13页 §4.2",
            raw_excerpt="【合成白皮书 p.13】4.2 拒付任务分派：系统按开立医嘱医师自动路由拒付答辩单，支持人工改派答辩组及责任医师。",
            is_synthetic=True,
        ),
        # 5. HN-T049 (▲): Ambiguous condition -> needs_review!
        CompanyFact(
            fact_id="FACT-HN-049",
            doc_id=doc_spec.doc_id,
            doc_name=doc_spec.name,
            doc_version=1,
            actor_role="bidder",
            actor_name=SYNTHETIC_BIDDER_NAME,
            product_name=SYNTHETIC_PRODUCT_NAME,
            product_model=SYNTHETIC_PRODUCT_MODEL,
            target_req_ids=["HN-T049"],
            capability_tags=["消息通知", "拒付答辩", "附件上传"],
            summary="系统默认通过企业微信/钉钉推送答辩通知并支持病历与费用调阅、附件上传；若要求个人微信推送，需医院提供认证公众号接口（适用条件待确认）。",
            actual_response_spec=(
                "XH-YB-V3.2 支持企业微信消息通知，医师端可在线调阅患者病历及住院药品/诊疗明细并上传截图或PDF佐证附件；"
                "注：若需推送至个人微信，需依托医院已认证微信公众号模板消息接口（待与采购人确认部署条件）。"
            ),
            scope="条件依赖：需确认医院微信接口形态",
            evidence_page_hint="产品白皮书v1 第14页 §4.4",
            raw_excerpt="【合成白皮书 p.14】4.4 移动端答辩：默认支持企业微信通知、病历费用联查及图片/文档上传；个人微信推送需依赖医院认证服务号接口。",
            is_synthetic=True,
        ),
        # 6. HN-R050: Base warranty 36 months (initial policy only 24 months -> mismatch!)
        CompanyFact(
            fact_id="FACT-HN-R050",
            doc_id=doc_spec.doc_id,
            doc_name=doc_spec.name,
            doc_version=1,
            actor_role="bidder",
            actor_name=SYNTHETIC_BIDDER_NAME,
            product_name=SYNTHETIC_PRODUCT_NAME,
            product_model=SYNTHETIC_PRODUCT_MODEL,
            target_req_ids=["HN-R050"],
            capability_tags=["售后服务", "免费维护", "响应时间"],
            summary="标准售后手册默认免费维护期为24个月（低于招标基础要求36个月）；7×24支持、1小时响应、4小时到场满足。",
            actual_response_spec=(
                "标准售后手册当前载明免费维护期为24个月，提供7×24小时技术支持、1小时内响应及4小时内现场处理。"
                "【缺口：免费维护期低于基础36个月要求，需企业授权补充质保承诺函】"
            ),
            metric_value=24,
            metric_unit="months",
            extra_metrics={"response_hours": 1, "onsite_hours": 4, "support_24x7": True},
            scope="标准售后条款（未含本项目特批延保）",
            evidence_page_hint="产品白皮书v1 第17页 售后章节",
            raw_excerpt="【合成售后手册 p.17】标准软件产品提供自验收合格起24个月免费维护，7×24小时热线，1小时响应，重大故障4小时到场。",
            is_synthetic=True,
        ),
        # 7. HN-R042: Extended warranty scoring tier (4/5/6 years -> 1/2/3 points).
        # Explicitly separated from HN-R050! Missing commitment in v1.
        # (No fact for HN-R042 in v1 -> missing_material; must NOT auto-claim 6 years!)
        # 8. HN-R040: Performance proof 4-piece bundle (only contract + first_invoice in v1 -> missing acceptance & invoice_lookup!)
        CompanyFact(
            fact_id="FACT-HN-R040",
            doc_id=doc_qual.doc_id,
            doc_name=doc_qual.name,
            doc_version=1,
            actor_role="bidder",
            actor_name=SYNTHETIC_BIDDER_NAME,
            product_name="某市三甲医院医保智能审核项目（2025）",
            product_model=SYNTHETIC_PRODUCT_MODEL,
            target_req_ids=["HN-R040"],
            capability_tags=["类似业绩", "合同", "首款发票"],
            summary="已归档1份近三年类似医保项目合同扫描件及首款发票扫描件，但缺少项目验收报告及税务平台发票查验打印件。",
            actual_response_spec=(
                "已提供2025年类似医保智能管理项目合同及首款发票（投标人主体一致），"
                "尚缺项目验收报告与加盖公章的发票查验结果打印件。"
            ),
            material_types=["contract", "first_invoice"],  # Missing: acceptance, invoice_lookup!
            scope="近三年类似医保项目业绩（1项）",
            evidence_page_hint="资质业绩材料包v1 第3-6页",
            raw_excerpt="【合成业绩包 p.3-6】含《医保智能审核系统建设合同》（2025年3月）及首笔款项增值税专票；未附验收报告及发票查验截图。",
            is_synthetic=True,
        ),
        # 9. HN-R039: Software copyright — AFFILIATE holder mismatch!
        CompanyFact(
            fact_id="FACT-HN-R039",
            doc_id=doc_qual.doc_id,
            doc_name=doc_qual.name,
            doc_version=1,
            actor_role="affiliate",  # NOT bidder!
            actor_name="【合成演示】星河医智（北京）关联研究院",
            product_name="医保智能审核与数据分析软件V3.0等6项软著",
            product_model=SYNTHETIC_PRODUCT_MODEL,
            target_req_ids=["HN-R039"],
            capability_tags=["软件著作权", "知识产权"],
            summary="已上传6项医保相关软件著作权证书，但登记著作权人为关联公司“星河医智（北京）关联研究院”，与投标主体不一致。",
            actual_response_spec=(
                "已归档6项医保类软件著作权登记证书，但权利人名称为关联公司而非本次投标人本体，不符合“权利人名称须与申请公司一致”要求。"
            ),
            metric_value=6,
            metric_unit="items",
            scope="关联公司名下软著（主体不符）",
            evidence_page_hint="资质业绩材料包v1 第8-12页",
            raw_excerpt="【合成软著包 p.8】软件著作权登记证书：著作权人“星河医智（北京）关联研究院”，共6项。",
            is_synthetic=True,
        ),
    ]

    if include_bulk_85:
        # Add realistic synthetic product facts for additional Henan technical items
        # (covering ~55% of non-core items while leaving ~45% genuinely missing/待补充 to reflect real drafting!).
        for idx in range(2, 86):
            req_id = f"HN-T{idx:03d}"
            if req_id in HN_CORE_DEMO_REQ_IDS:
                continue
            if idx % 3 == 0:
                # Leave ~1/3 missing so gaps are visible across the 85-item table
                continue
            facts.append(
                CompanyFact(
                    fact_id=f"FACT-{req_id}",
                    doc_id=doc_spec.doc_id,
                    doc_name=doc_spec.name,
                    doc_version=1,
                    actor_role="bidder",
                    actor_name=SYNTHETIC_BIDDER_NAME,
                    product_name=SYNTHETIC_PRODUCT_NAME,
                    product_model=SYNTHETIC_PRODUCT_MODEL,
                    target_req_ids=[req_id],
                    capability_tags=["医保智能管理系统标准功能"],
                    summary=f"XH-YB-V3.2 标准版已内置对应功能模块，具备配置化查询、权限管控及台账导出能力（对应条目 {req_id}）。",
                    actual_response_spec=(
                        f"所投星河医保智能管理平台（XH-YB-V3.2）标准版本已实现该业务能力，支持医院按科室/险种/时间口径"
                        f"在线配置与结果导出，配套功能截图见企业产品白皮书v1对应章节（条目编号 {req_id}）。"
                    ),
                    scope="标准软件功能",
                    evidence_page_hint=f"产品白皮书v1 附录A-{idx:02d}",
                    raw_excerpt=f"【合成白皮书 附录A-{idx:02d}】XH-YB-V3.2 对应能力清单条目 {req_id}：已通过内部功能验证。",
                    is_synthetic=True,
                )
            )

    doc_spec.sha256 = _sha256_obj([f.model_dump() for f in facts if f.doc_id == doc_spec.doc_id])
    doc_qual.sha256 = _sha256_obj([f.model_dump() for f in facts if f.doc_id == doc_qual.doc_id])
    return [doc_spec, doc_qual], facts


def build_initial_shaanxi_corpus() -> tuple[list[DocumentRecord], list[CompanyFact]]:
    """Build synthetic company corpus for Shaanxi 8-column cross-template regression."""
    doc = DocumentRecord(
        doc_id="doc-sx-spec-v1",
        role="company_doc",
        name="【合成】智教互联智慧黑板与触控一体机技术白皮书_v1.json",
        version=1,
        is_synthetic=True,
        page_count=10,
        summary="陕西8列技术指标偏离表跨模板回归用合成资料（含SX-T177光效单位OCR警示用例）",
    )
    facts = [
        CompanyFact(
            fact_id="FACT-SX-001",
            doc_id=doc.doc_id,
            doc_name=doc.name,
            doc_version=1,
            actor_role="bidder",
            actor_name="【合成演示】智教互联设备有限公司",
            product_name="智慧黑板",
            product_model="ZJ-HB86-Pro",
            target_req_ids=["SX-T001"],
            summary="ZJ-HB86-Pro 智慧黑板采用一体化金属边框与防眩光钢化玻璃面板，符合招标结构与显示尺寸要求。",
            actual_response_spec="所投 ZJ-HB86-Pro 智慧黑板配备86英寸防眩光纳米触控玻璃、一体化铝镁合金边框，附第三方检测报告（编号ZJ-2025-001）。",
            evidence_page_hint="检测报告 ZJ-2025-001 第2页",
            raw_excerpt="【合成检测报告】ZJ-HB86-Pro 智慧黑板整机外观与显示规格检测合格。",
            is_synthetic=True,
        ),
        CompanyFact(
            fact_id="FACT-SX-177",
            doc_id=doc.doc_id,
            doc_name=doc.name,
            doc_version=1,
            actor_role="bidder",
            actor_name="【合成演示】智教互联设备有限公司",
            product_name="护眼灯具/配套部件",
            product_model="ZJ-LED-18",
            target_req_ids=["SX-T177"],
            summary="实测光效为 15 lm/W（满足原PDF要求 ≥12lm/w，但OCR原文误识为 ≥121m/w，需保留警示并人工核对原件）。",
            actual_response_spec="所投 ZJ-LED-18 配套照明模组实测系统光效 15 lm/W（第三方光学检测报告第5页）；提示：招标原文OCR存在 l/1 疑似误识，已提请核对原件。",
            metric_value=15,
            metric_unit="lm/w",
            evidence_page_hint="光学检测报告 第5页",
            raw_excerpt="【合成光学报告】实测光效 15.0 lm/W，高于 12 lm/W 基准要求。",
            is_synthetic=True,
        ),
    ]
    doc.sha256 = _sha256_obj([f.model_dump() for f in facts])
    return [doc], facts


# Built-in one-click synthetic supplement packages for live demo & automated M3 verification!
BUILTIN_SUPPLEMENTS: dict[str, dict[str, Any]] = {
    "supp_01_tech_warranty": {
        "supplement_id": "supp_01_tech_warranty",
        "title": "补件1：XH-YB-V3.2 四色预警/12期预测参数表 + 36个月维护与6年质保授权承诺函",
        "description": "补齐 HN-T013(▲) 缺失参数、用 V3.2 替换 HN-T024(▲) 旧型号 V2.0、补齐 HN-R050(36个月基础维护) 与 HN-R042(6年3分延长质保授权承诺)。",
        "doc_id": "doc-supp-01",
        "doc_name": "【合成补件1】XH-YB-V3.2补全参数及企业授权质保承诺函_v2.json",
        "facts": [
            {
                "fact_id": "FACT-HN-013-V2",
                "actor_role": "bidder",
                "actor_name": SYNTHETIC_BIDDER_NAME,
                "product_name": SYNTHETIC_PRODUCT_NAME,
                "product_model": SYNTHETIC_PRODUCT_MODEL,
                "target_req_ids": ["HN-T013"],
                "capability_tags": ["监控预警", "四色指示灯", "同比箭头"],
                "summary": "XH-YB-V3.2 支持为每个医保监控指标自定义上限、目标值、下限多级警戒线，界面以蓝(优)/绿(良)/黄(中)/红(差)四色指示灯及同比增减箭头呈现。",
                "actual_response_spec": (
                    "所投星河医保智能管理平台（XH-YB-V3.2）“指标警戒线配置中心”支持按指标独立设置上限、目标值、"
                    "下限三级阈值；监控大屏以蓝（优）、绿（良）、黄（中）、红（差）四色信号灯配合同比上升/下降箭头"
                    "实时预警，附第三方功能测试报告第7页界面实测截图。"
                ),
                "scope": "医保指标监控预警",
                "evidence_page_hint": "补件1 测试报告第7页 §3.1",
                "raw_excerpt": "【合成补件1 p.7】XH-YB-V3.2 指标预警支持上限/目标值/下限三级阈值，四色灯（蓝优、绿良、黄中、红差）及去年同期对比箭头实测通过。",
            },
            {
                "fact_id": "FACT-HN-024",
                "actor_role": "bidder",
                "actor_name": SYNTHETIC_BIDDER_NAME,
                "product_name": SYNTHETIC_PRODUCT_NAME,
                "product_model": SYNTHETIC_PRODUCT_MODEL,  # Fixed from V2.0 -> V3.2!
                "target_req_ids": ["HN-T024"],
                "capability_tags": ["长期指标预测模型", "12期预测"],
                "summary": "已替换为所投型号 XH-YB-V3.2 说明：内置 ARIMA/指数平滑时间序列模型，可按12个月历史趋势预测未来12期基金、门诊与住院收入。",
                "actual_response_spec": (
                    "所投星河医保智能管理平台（XH-YB-V3.2）内置时间序列预测引擎，按月度顺序分析近12个月历史指标"
                    "波动趋势，支持对未来12期医保基金收入、门诊收入、住院收入等关键指标自动生成预测曲线与置信区间（见补件1第9页）。"
                ),
                "metric_value": 12,
                "metric_unit": "months",
                "scope": "长期指标预测模型（XH-YB-V3.2）",
                "evidence_page_hint": "补件1 产品参数确认函第9页",
                "raw_excerpt": "【合成补件1 p.9】XH-YB-V3.2 长期指标预测模型支持12个月历史趋势分析及未来12期基金/门诊/住院收入预测。",
            },
            {
                "fact_id": "FACT-HN-R050",
                "actor_role": "bidder",
                "actor_name": SYNTHETIC_BIDDER_NAME,
                "product_name": SYNTHETIC_PRODUCT_NAME,
                "product_model": SYNTHETIC_PRODUCT_MODEL,
                "target_req_ids": ["HN-R050"],
                "capability_tags": ["免费维护36个月", "7x24支持", "1小时响应", "4小时到场"],
                "summary": "企业授权承诺函明确：基础免费维护期 36 个月，永久 7×24 技术支持，1 小时响应，4 小时内到场。",
                "actual_response_spec": (
                    "依据企业加盖公章的专项售后承诺函，本项目提供36个月基础免费维护期，永久7×24小时技术支持，"
                    "1小时内故障响应，无法1小时排除或需现场处置时4小时内到达现场（见补件1第11页）。"
                ),
                "metric_value": 36,
                "metric_unit": "months",
                "extra_metrics": {"response_hours": 1, "onsite_hours": 4, "support_24x7": True},
                "scope": "本项目专项基础维护承诺",
                "evidence_page_hint": "补件1 质保承诺函第11页",
                "raw_excerpt": "【合成补件1 p.11】本公司正式承诺：为本项目提供自验收合格起36个月免费维护，永久7×24小时技术支持、1小时响应、4小时到场。",
            },
            {
                "fact_id": "FACT-HN-R042-V2",
                "actor_role": "bidder",
                "actor_name": SYNTHETIC_BIDDER_NAME,
                "product_name": SYNTHETIC_PRODUCT_NAME,
                "product_model": SYNTHETIC_PRODUCT_MODEL,
                "target_req_ids": ["HN-R042"],
                "capability_tags": ["延长质保", "6年免费质保", "企业授权"],
                "summary": "企业法定代表人授权出具《延长免费质保承诺函》：在满足36个月基础维护前提下，承诺提供6年免费质保服务（对应3分档）。",
                "actual_response_spec": (
                    "经企业法定代表人正式授权，在全面响应36个月基础维护要求的基础上，进一步承诺提供共计6年免费质保服务"
                    "（满足招标文件6年得3分评分档要求，附签章授权承诺函见补件1第12页）。"
                ),
                "metric_value": 6,
                "metric_unit": "years",
                "extra_metrics": {"authorized_by_company": True, "score_tier_points": 3},
                "scope": "本项目延长质保加分承诺",
                "evidence_page_hint": "补件1 延长质保授权函第12页",
                "raw_excerpt": "【合成补件1 p.12】经公司授权，承诺本项目免费质保期延长至6年（满足第27页6年得3分条款）。",
            },
        ],
    },
    "supp_02_performance_proof": {
        "supplement_id": "supp_02_performance_proof",
        "title": "补件2：类似医保业绩验收报告与发票查验打印件 + 投标人本体软著清单",
        "description": "补齐 HN-R040 缺失的验收报告(acceptance)与发票查验结果(invoice_lookup)，并替换为投标人本体名下6项软著解决 HN-R039 主体不一致。",
        "doc_id": "doc-supp-02",
        "doc_name": "【合成补件2】验收报告-发票查验件及投标人本体软著包_v2.json",
        "facts": [
            {
                "fact_id": "FACT-HN-R040",
                "actor_role": "bidder",
                "actor_name": SYNTHETIC_BIDDER_NAME,
                "product_name": "某市三甲医院医保智能审核项目（2025）",
                "product_model": SYNTHETIC_PRODUCT_MODEL,
                "target_req_ids": ["HN-R040"],
                "capability_tags": ["类似业绩", "合同", "验收报告", "首款发票", "发票查验"],
                "summary": "已补齐4件套：项目合同 + 医院签章验收报告 + 首款发票 + 国家税务总局全国增值税发票查验平台打印件（加盖公章），主体均为投标人本体。",
                "actual_response_spec": (
                    "已完整提供2025年某市三甲医院医保智能管理项目四件套佐证材料：合同、医院盖章验收报告、"
                    "首款发票及加盖投标人公章的发票查验结果打印件（主体与投标人完全一致，见补件2第1-6页）。"
                ),
                "material_types": ["contract", "acceptance", "first_invoice", "invoice_lookup"],
                "scope": "近三年类似医保项目业绩（四件套齐备）",
                "evidence_page_hint": "补件2 第1-6页",
                "raw_excerpt": "【合成补件2 p.1-6】补齐《项目终验报告》（甲方盖章）及全国增值税发票查验平台打印件（投标人盖章），四件套材料完整。",
            },
            {
                "fact_id": "FACT-HN-R039",
                "actor_role": "bidder",
                "actor_name": SYNTHETIC_BIDDER_NAME,
                "product_name": "医保智能审核/数据分析/监控预警等6项本体软件著作权",
                "product_model": SYNTHETIC_PRODUCT_MODEL,
                "target_req_ids": ["HN-R039"],
                "capability_tags": ["软件著作权", "投标人本体"],
                "summary": "已替换为投标人“星河医智科技有限公司”本体名下6项医保相关软件著作权证书，权利人名称与投标主体完全一致。",
                "actual_response_spec": (
                    "已提供投标人本体“【合成演示】星河医智科技有限公司”名下6项医保管理相关软件著作权登记证书，"
                    "权利人名称与申请公司完全一致，符合第27页6项满分条件（见补件2第7-12页）。"
                ),
                "metric_value": 6,
                "metric_unit": "items",
                "scope": "投标人本体名下软著（6项）",
                "evidence_page_hint": "补件2 第7-12页",
                "raw_excerpt": "【合成补件2 p.7-12】6项医保类软件著作权登记证书，著作权人均为“【合成演示】星河医智科技有限公司”。",
            },
        ],
    },
    "supp_03_spec_revision": {
        "supplement_id": "supp_03_spec_revision",
        "title": "补件3：门诊费用统计模块参数修订（演示“已确认行自动失效待复核、无关行保持不动”）",
        "description": "仅更新 HN-T001 对应的企业事实版本，验证依赖追踪：HN-T001 旧确认立即失效转待复核，而 HN-T047 等无关行的人工编辑与确认状态完整保留。",
        "doc_id": "doc-supp-03",
        "doc_name": "【合成补件3】XH-YB-V3.2门诊统计模块参数变更通知_v2.json",
        "facts": [
            {
                "fact_id": "FACT-HN-001",
                "actor_role": "bidder",
                "actor_name": SYNTHETIC_BIDDER_NAME,
                "product_name": SYNTHETIC_PRODUCT_NAME,
                "product_model": SYNTHETIC_PRODUCT_MODEL,
                "target_req_ids": ["HN-T001"],
                "capability_tags": ["门诊费用统计", "口径变更"],
                "summary": "产品白皮书v2更新：门诊费用统计模块新增医保DIP/DRG分组交叉筛选，同时调整了历史期次导出格式（需复核既有响应文本）。",
                "actual_response_spec": (
                    "星河医保智能管理平台（XH-YB-V3.2 v2修订版）“门诊费用多维分析”模块除支持险种、机构、科室、"
                    "医生及日期筛选外，新增DIP/DRG病种组交叉汇总与标准Excel/OFD双格式导出（见补件3第2页）。"
                ),
                "scope": "门诊医保费用统计（v2修订）",
                "evidence_page_hint": "补件3 参数变更通知第2页",
                "raw_excerpt": "【合成补件3 p.2】XH-YB-V3.2 门诊费用统计模块参数修订：新增DIP/DRG分组交叉筛选并更新导出规范。",
            },
        ],
    },
}
