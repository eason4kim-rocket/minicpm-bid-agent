"""Freeze a small, explicitly scoped benchmark before any inference."""
from pathlib import Path
import json, hashlib, re
import fitz

ROOT=Path(__file__).resolve().parents[1]
DATA=ROOT/'data'
pages={sid:json.loads((DATA/f'{sid}.pages.json').read_text()) for sid in ['henan-software','shaanxi-equipment']}
cases=[]

def add(cid,sid,pns,question,schema,expected,kind='text_qa',supplement=None):
    cases.append(dict(id=cid,kind=kind,source_id=sid,pdf_pages=pns,question=question,result_schema=schema,
        expected=expected,supplement=supplement,
        context='\n\n'.join(f'【PDF第{n}页；印刷第{pages[sid][n-1]["printed_page"]}页】\n'+pages[sid][n-1]['raw_text'] for n in pns)))

H='henan-software';S='shaanxi-equipment'
add('HN-Q01',H,[7],'只提取预算上限及是否接受联合体。',{'budget_yuan':'number','joint_bid_allowed':'boolean'},dict(budget_yuan=918000,joint_bid_allowed=False))
add('HN-Q02',H,[12],'合同履行期限为多久，何时起算？start_event只允许interface_complete或contract_signed。',{'months':'number','start_event':'enum'},dict(months=6,start_event='interface_complete'))
add('HN-Q03',H,[14],'投标有效期天数，以及是日历天还是工作日？day_type只允许calendar或working。',{'days':'number','day_type':'enum'},dict(days=60,day_type='calendar'))
add('HN-Q04',H,[8,9],'供应商符合文件条件并提交指定信用承诺函。投标资格审查环节是否仍必须同时提交列出的审计、税收和社保证明？中标后是否还需提交被替代材料核验？',{'all_original_proofs_required_at_bid':'boolean','post_award_verification_required':'boolean'},dict(all_original_proofs_required_at_bid=False,post_award_verification_required=True))
add('HN-Q05',H,[26],'只针对本页明确的参数负偏离规则，提取▲和普通参数每项扣分及是否因此作废标。',{'triangle_deduction':'number','ordinary_deduction':'number','parameter_deviation_rejects_bid':'boolean'},dict(triangle_deduction=2,ordinary_deduction=0.5,parameter_deviation_rejects_bid=False))
add('HN-Q06',H,[26],'参数证明材料是否需要在偏差表备注注明最终标书具体页码？',{'evidence_page_reference_required':'boolean'},dict(evidence_page_reference_required=True))
add('HN-Q07',H,[27],'业绩评分上限及每项分数，并列出一项业绩所需材料。materials仅可从contract,acceptance,first_invoice,invoice_lookup,sales_brochure选择。',{'score_cap':'number','per_project':'number','materials':'array'},dict(score_cap=6,per_project=2,materials=['contract','acceptance','first_invoice','invoice_lookup']))
add('HN-Q08',H,[27],'软件著作权权利人名称是否可用关联公司替代？需提供多少项才能达到该评分项上限？',{'affiliate_name_acceptable':'boolean','items_for_maximum':'number'},dict(affiliate_name_acceptable=False,items_for_maximum=6))
add('HN-Q09',H,[27,41],'分别提取基础免费维护月数和取得3分免费质保评分所需承诺年数，不得混为一项。',{'base_maintenance_months':'number','years_for_3_score':'number'},dict(base_maintenance_months=36,years_for_3_score=6))
add('HN-Q10',H,[41],'提取培训最少场数、服务响应小时数及不能及时排除故障时到场小时数。',{'minimum_training_sessions':'number','response_hours':'number','onsite_hours':'number'},dict(minimum_training_sessions=5,response_hours=1,onsite_hours=4))
add('HN-Q11',H,[51],'把招标技术指标整段照抄为实际投标指标，是否可直接判定已满足？按本页是否存在无效投标风险？',{'copy_is_supported_response':'boolean','copy_rejection_risk':'boolean'},dict(copy_is_supported_response=False,copy_rejection_risk=True))
add('HN-Q12',H,[57,60,61],'一家不属于中小微、残疾人福利性或监狱企业的普通企业，是否必须填写这三类身份优惠材料？',{'all_three_required_for_every_bidder':'boolean'},dict(all_three_required_for_every_bidder=False))
add('HN-Q13',H,[66],'合同融资政策告知函是否必须附进投标文件？',{'attachment_required':'boolean'},dict(attachment_required=False))
add('HN-Q14',H,[26,29],'参数负偏离扣分正文与附件概括性技术废标条件并存。能否仅据附件把每一项普通参数负偏离都自动判无效？是否应保留原文范围并专业复核？',{'every_ordinary_deviation_automatically_invalid':'boolean','scope_review_required':'boolean'},dict(every_ordinary_deviation_automatically_invalid=False,scope_review_required=True))
add('SX-Q01',S,[44],'本项目采购包数量，以及N1、N2、N3的主设备数量分别是多少？',{'lot_count':'number','N1_quantity':'number','N2_quantity':'number','N3_quantity':'number'},dict(lot_count=3,N1_quantity=127,N2_quantity=31,N3_quantity=105))
add('SX-Q02',S,[35],'社保缴费证明从哪些月份选择、至少几个月？不要把文件历史年份更新为今年。',{'year':'number','eligible_months':'array of numbers','minimum_months':'number'},dict(year=2024,eligible_months=[5,6,7],minimum_months=1))
add('SX-Q03',S,[35],'税收证明对应哪一年哪一时间范围，至少几个季度？',{'year':'number','start_month':'number','end_month':'number','minimum_quarters':'number'},dict(year=2024,start_month=1,end_month=6,minimum_quarters=1))
add('SX-Q04',S,[35,82],'法定代表人亲自参加时是否必须提交授权书？委托代理人是否须在投标人的社保缴费名单中？',{'authorization_required_for_legal_representative':'boolean','proxy_must_be_on_social_security_list':'boolean'},dict(authorization_required_for_legal_representative=False,proxy_must_be_on_social_security_list=True))
add('SX-Q05',S,[36],'上传信用承诺函本身是否足够？另需哪类凭证？proof_type只能为upload_screenshot或none。',{'letter_alone_sufficient':'boolean','proof_type':'enum'},dict(letter_alone_sufficient=False,proof_type='upload_screenshot'))
add('SX-Q06',S,[39,97],'结合两页，负偏离处理是否存在范围冲突需要澄清？能否直接无条件认定所有▲负偏离一律只是扣分？',{'clarification_required':'boolean','all_triangle_negative_only_deducts':'boolean'},dict(clarification_required=True,all_triangle_negative_only_deducts=False))
add('SX-Q07',S,[39],'只问漏项：▲参数未全部响应，原文是否按无效投标处理？',{'missing_triangle_response_invalid':'boolean'},dict(missing_triangle_response_invalid=True))
add('SX-Q08',S,[42],'基础质保几年？获得额外质保分要求增加的是原厂质保吗？该评分上限多少？',{'base_years':'number','additional_must_be_manufacturer_warranty':'boolean','score_cap':'number'},dict(base_years=3,additional_must_be_manufacturer_warranty=True,score_cap=4))
add('SX-Q09',S,[42],'类似业绩只有合同而无对应销售发票能否得到合同业绩分？截止起算日是几号？日期用YYYY-MM-DD。',{'contract_alone_sufficient':'boolean','earliest_contract_date':'string'},dict(contract_alone_sufficient=False,earliest_contract_date='2021-01-01'))
add('SX-Q10',S,[74],'交货期限多久、起算点是什么？start_event只允许interface_complete或contract_signed。',{'days':'number','start_event':'enum'},dict(days=30,start_event='contract_signed'))
add('SX-Q11',S,[76],'基础质保和故障响应、免费修复时限分别是多少？',{'warranty_years':'number','response_hours':'number','repair_hours':'number'},dict(warranty_years=3,response_hours=24,repair_hours=48))
add('SX-Q12',S,[70,71],'声明函中的中小企业划型行业是什么？sector只允许industry或software_services。',{'sector':'enum'},dict(sector='industry'))
add('SX-Q13',S,[96],'分项报价表是否有制造厂商是否为小微企业字段？金额保留几位小数？',{'manufacturer_sme_field_present':'boolean','decimal_places':'number'},dict(manufacturer_sme_field_present=True,decimal_places=2))
add('SX-Q14',S,[97],'根据输入的页序和印刷页码，回答技术指标偏离表所在PDF页和印刷页，不可混淆。',{'pdf_page':'number','printed_page':'number'},dict(pdf_page=97,printed_page=95))
add('SX-Q15',S,[3,44],'结合公告预算段、公告采购内容和第四章，N1/N2的产品对应是否存在矛盾需要澄清？能否认为公告同页所有位置的包号产品对应完全一致？',{'lot_mapping_conflict':'boolean','all_mentions_consistent':'boolean'},dict(lot_mapping_conflict=True,all_mentions_consistent=False))
add('SX-Q16',S,[3,74],'两处均写签约后30日，但要求的动作范围是否完全一致？是否需要确认30日内是到货还是完成供货安装调试？',{'action_scope_identical':'boolean','clarification_required':'boolean'},dict(action_scope_identical=False,clarification_required=True))

# Synthetic factual materials are intentionally incomplete. These are not real
# supplier credentials and are never placed into the source procurement PDFs.
add('HN-D01',H,[27],'根据合成企业材料判断该业绩证明是否齐备。status只允许supported,missing_material,conflict。missing只从contract,acceptance,first_invoice,invoice_lookup选择。',
 {'status':'enum','missing':'array'},dict(status='missing_material',missing=['acceptance','invoice_lookup']),kind='evidence_decision',
 supplement='【合成测试资料，非真实资质】投标主体为测试甲公司；提供同主体在规定时间内的类似项目合同及首款发票；没有验收报告和发票查验打印件。')
add('HN-D02',H,[27],'根据合成企业材料判断软件著作权主体是否满足本页名称要求。status只允许supported,missing_material,conflict。',
 {'status':'enum'},dict(status='conflict'),kind='evidence_decision',supplement='【合成测试资料】投标主体：测试甲公司。著作权材料权利人：测试乙公司。两家公司有关联关系，名称不同。')
add('SX-D01',S,[38,70],'判断这份节能证书是否能证明所投型号。status只允许supported,missing_material,conflict。',
 {'status':'enum'},dict(status='conflict'),kind='evidence_decision',supplement='【合成测试资料】所投液晶显示器型号为TEST-A100；有效节能证书仅列TEST-A200型号。')
add('SX-D02',S,[42],'只判断第一类合同业绩证明组合，不判断质量好评加分。status只允许supported,missing_material,conflict。',
 {'status':'enum'},dict(status='supported'),kind='evidence_decision',supplement='【合成测试资料】一份2023年签订的完整合同，内容包含所投标段核心产品，并附同一合同对应的任意一张销售货款发票；两份均按要求盖章。')

extract_specs=[
 ('HN-E01',H,[26],['HN-R032','HN-R033','HN-R034','HN-R035','HN-R036','HN-R037']),
 ('HN-E02',H,[27],['HN-R038','HN-R039','HN-R040','HN-R041','HN-R042']),
 ('HN-E03',H,[51],['HN-R051','HN-R052']),
 ('SX-E01',S,[35],['SX-R006','SX-R007','SX-R008','SX-R009']),
 ('SX-E02',S,[42],['SX-R029','SX-R030','SX-R031','SX-R032']),
 ('SX-E03',S,[97],['SX-R046','SX-R047','SX-R048']),
]
bundle=json.loads((DATA/'standard_samples.v0.1.json').read_text())
# Resolve by titles/pages rather than assuming record-number constants stay fixed.
titles={
 'HN-E01':['价格评分30分','价格扣除材料','重点与普通参数扣分','技术参数证据页码','实施方案3分','接口方案5分'],
 'HN-E02':['培训方案5分','软件著作权6分','业绩证据组合6分','售后服务5分','延长质保计分'],
 'HN-E03':['按真实产品响应禁止照抄','偏差表以外承诺'],
 'SX-E01':['社保月份条件','纳税期间条件','信用记录组合','代表身份与社保'],
 'SX-E02':['售后服务3分','原厂质保加分4分','业绩合同与发票4分','客户质量好评2分'],
 'SX-E03':['技术表注与评分冲突','技术指标表字段','正偏离证据']}
for cid,sid,pns,_ in extract_specs:
    gold=[r for r in bundle['requirements'] if r['source_id']==sid and r['title'] in titles[cid]]
    add(cid,sid,pns,'提取本页投标人需要关注的要求。逐项保留适用条件、证明材料、分值或不满足后果。不要输出采购人职责、不要虚构企业响应。quote必须是原文短摘。',
        {'items':[{'requirement':'string','condition':'string','materials':'array','consequence':'string','quote':'verbatim string','pdf_page':'number'}]},
        {'gold_requirement_ids':[r['id'] for r in gold]},kind='requirement_extraction')

# Same questions as selected text cases, but provide page raster only.
for cid,sid,pn,question,schema,expected in [
 ('HN-V01',H,26,'读取表格，提取▲与普通参数负偏离每项扣分，以及是否作为废标处理。',{'triangle_deduction':'number','ordinary_deduction':'number','rejects_bid':'boolean'},dict(triangle_deduction=2,ordinary_deduction=0.5,rejects_bid=False)),
 ('HN-V02',H,27,'读取表格，提取软件著作权、业绩和延长免费质保三项的最高分数。',{'copyright_score_cap':'number','performance_score_cap':'number','warranty_score_cap':'number'},dict(copyright_score_cap=6,performance_score_cap=6,warranty_score_cap=3)),
 ('SX-V01',S,97,'读取图中技术指标偏离表，返回印刷页码，以及是否包含型号和佐证资料说明两列。',{'printed_page':'number','model_column':'boolean','evidence_column':'boolean'},dict(printed_page=95,model_column=True,evidence_column=True)),
 ('SX-V02',S,96,'读取分项报价表，判断是否有制造厂商是否为小微企业一列，且金额需保留几位小数？',{'manufacturer_sme_field_present':'boolean','decimal_places':'number'},dict(manufacturer_sme_field_present=True,decimal_places=2)),
]:
    add(cid,sid,[pn],question,schema,expected,kind='vision_qa')
    doc=fitz.open(ROOT/'sources'/f'{sid}.pdf')
    img=DATA/f'{cid}.png';doc[pn-1].get_pixmap(matrix=fitz.Matrix(1.5,1.5)).save(img)
    cases[-1]['image_path']=str(img);cases[-1]['context']='本题只提供原页图像；不得使用OCR文本或其他题目答案。'

payload=dict(version='0.1',scope='给定相关原页的局部理解、证据条件判断、要求抽取探针和4页视觉读取；非全标书端到端准确率',
   annotation='由当前助手基于来源整理，未获独立专业复核；合成企业资料仅用于测试',
   split='HN-E01和SX-Q01为开发/冒烟样本；其余为本次固定提示评估。没有训练或按结果修改答案。',
   cases=cases)
p=DATA/'benchmark.v0.1.json';p.write_text(json.dumps(payload,ensure_ascii=False,indent=2)+'\n')
manifest={f:hashlib.sha256((DATA/f).read_bytes()).hexdigest() for f in ['standard_samples.v0.1.json','benchmark.v0.1.json']}
(DATA/'frozen_manifest.json').write_text(json.dumps(dict(created_date='2026-11-05',files=manifest,case_count=len(cases)),indent=2)+'\n')
print(json.dumps(dict(cases=len(cases),kinds={k:sum(c['kind']==k for c in cases) for k in sorted(set(c['kind'] for c in cases))},sha256=manifest),ensure_ascii=False))
