"""Build a source-linked tender sample set without calling a language model."""
from pathlib import Path
import json, re, hashlib, datetime, csv
import fitz

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'data'
DATA.mkdir(exist_ok=True)

def norm(s):
    return re.sub(r'\s+', '', s or '')

SOURCES = {s['name']: s for s in json.loads((ROOT/'sources/sources.json').read_text())}
PAGES = {}
for sid in SOURCES:
    doc = fitz.open(ROOT/'sources'/f'{sid}.pdf')
    pp = []
    for i, page in enumerate(doc):
        raw = page.get_text()
        printed = re.search(r'第\s*(\d+)\s*页\s*共', raw)
        tail = [s.strip() for s in raw.splitlines() if s.strip()]
        printed = int(printed.group(1)) if printed else (int(tail[0]) if sid == 'henan-software' and tail and tail[0].isdigit() else None)
        pp.append(dict(source_id=sid,pdf_page=i+1,printed_page=printed,text=page.get_text(sort=True),raw_text=raw,
            blocks=[dict(block_id=f'{sid}:p{i+1}:b{j}',bbox=list(b[:4]),text=b[4]) for j,b in enumerate(page.get_text('blocks')) if isinstance(b[4],str)]))
    PAGES[sid] = pp
    (DATA/f'{sid}.pages.json').write_text(json.dumps(pp,ensure_ascii=False,indent=2))

requirements=[]
def add(sid, page, category, title, requirement, anchor, materials='', condition='始终适用', consequence='按项目原文核对', scope='全部', related=None, review='已逐条核对来源'):
    p=PAGES[sid][page-1]
    if norm(anchor) not in norm(p['raw_text']):
        raise ValueError(f'Anchor absent: {sid} p{page}: {anchor}')
    prefix='HN' if sid=='henan-software' else 'SX'
    rid=f'{prefix}-R{sum(r["source_id"]==sid and r["origin"]=="curated" for r in requirements)+1:03d}'
    blocks=[b for b in p['blocks'] if norm(anchor) in norm(b['text'])]
    if not blocks:
        terms=[norm(anchor)[i:i+8] for i in range(0,len(norm(anchor)),8)]
        blocks=[b for b in p['blocks'] if any(t and t in norm(b['text']) for t in terms)]
    refs=[dict(source_id=sid,pdf_page=page,printed_page=p['printed_page'],anchor=anchor,
               block_ids=[b['block_id'] for b in blocks],bboxes=[b['bbox'] for b in blocks])]
    for pn,an in related or []:
        q=PAGES[sid][pn-1]
        if norm(an) not in norm(q['raw_text']): raise ValueError(f'Related anchor absent {sid} {pn} {an}')
        refs.append(dict(source_id=sid,pdf_page=pn,printed_page=q['printed_page'],anchor=an))
    requirements.append(dict(id=rid,source_id=sid,category=category,title=title,requirement=requirement,
      materials=[x for x in materials.split('；') if x],condition=condition,consequence=consequence,scope=scope,
      references=refs,review_status=review,origin='curated',response_status='待提供企业材料',supplier_response='',supplier_evidence='',deviation='待核实'))
    return rid

HN='henan-software';SX='shaanxi-equipment'
# Each record is a task-level requirement. Compound requirements remain explicitly
# compound and are not counted as individually expert-reviewed atomic obligations.
H=[
(7,'项目','预算及最高限价','本包预算及最高限价均为918000元，不能与报价或评审价格混淆。','最高限价：918000.00','报价表'),
(12,'实质性','报价不得超最高限价','报价超过918000元按无效投标处理。','投标报价超过预算价（最高限价）按无效投标处理','投标报价；分项报价表'),
(7,'范围','单包采购','一个采购包，包含运输、安装、调试、培训和售后等服务。','本次采购共分为一个包','方案；报价范围'),
(12,'实质性','履行期限与起算点','接口完成后6个月内完成开发、安装、调试、功能完善、培训并通过最终验收。','接口完成后6个月内','实施计划；期限承诺'),
(12,'实质性','质量与验收','达到国家及行业合格标准并通过采购人验收。','达到国家及相关行业合格标准','质量承诺'),
(7,'资格','不接受联合体','本项目不接受联合体投标。','是否接受联合体投标：否','投标承诺'),
(7,'范围','不接受进口产品','本项目不接受进口产品。','是否接受进口产品：否','产品说明'),
(8,'资格','非中小企业专门采购','项目非专门面向中小企业，不能据此排除大型企业。','本项目非专门面向中小企业采购','企业基本信息'),
(8,'资格','无特定资格','文件列明特定资格要求为无，不应凭空增加证书门槛。','本项目的特定资格要求：无',''),
(8,'资格','关联企业限制','同一负责人或直接控股、管理关系的不同单位不得参加同一合同项下采购。','单位负责人为同一人或者存在直接控股','关联关系说明；投标承诺'),
(8,'资格','信用查询窗口','提供要求渠道信用记录网页截图，查询时点在公告发布至投标截止之间。','提供查询网页截图','信用查询网页截图'),
(8,'条件材料','信用承诺替代机制','符合条件时以指定书面信用承诺替代所列财务、税收、社保、履约能力及无重大违法证明；不是豁免资格条件。','不再需要提供以下证明材料','信用承诺函'),
(8,'条件材料','财务证明替代项','替代范围含2023或2024年度审计报告或基本开户银行资信证明。','2023 年度或2024 年度财务审计报告','审计报告或资信证明'),
(8,'条件材料','税收证明替代项','替代范围含开标前12个月内任意3个月纳税证明；免税按文件提供证明。','任意3 个月纳税证明','纳税证明或免税证明'),
(8,'条件材料','社保证明替代项','替代范围含开标前12个月内任意3个月社保证明；原文免缴情形措辞需保留核对。','任意3 个月缴纳社会保障证明','社保证明或例外证明'),
(9,'履约阶段','承诺替代材料后续核验','中标后、发出通知书前提交被承诺替代的材料核验。','经核验无误后，由采购人发出中标','被替代的资格证明'),
(9,'程序','平台注册与CA','注册诚信库并办理CA，使用指定工具获取和编制文件。','必须办理CA 数字证书','平台登记；CA证书'),
(10,'程序','持续获取澄清','关注答疑澄清和控制价菜单，新增文件自行下载。','是否有新的答疑澄清文件或控制价文件','澄清修改文件'),
(14,'程序','澄清接收确认','收到澄清文件后24小时内确认。','在收到相应澄清文件后24小时内','接收确认记录'),
(14,'程序','修改接收确认','收到修改文件后24小时内确认。','在收到相应修改文件后24小时内','修改确认记录'),
(18,'程序','同内容变更优先次序','同一内容澄清、修改、补充不一致时，以交易系统最后发出的文件为准；不覆盖无关条款。','以最后在信阳市公共资源交易系统发出的文件为准','各版本澄清文件'),
(14,'实质性','投标有效期','从投标截止日起60日历天。','60日历天（从投标截止之日算起）','投标函附录'),
(14,'程序','电子签章','要求公章处加投标人CA印章，要求代表签字处按文件签名或CA印章。','都须加盖投标人的CA印章','签章文件'),
(14,'程序','提交格式份数','提交一份加密XYTF电子文件。','加密的电子投标文件壹份','加密电子投标文件'),
(15,'程序','上传成功回执','截止前上传指定位置且收到上传成功回复；生成Word不等于提交完成。','上传成功','平台上传回执'),
(15,'程序','不见面开标','无需现场、无需非加密文件或现场原件；按平台参与开标。','无需到达现场提交原件资料','线上开标记录'),
(15,'项目','无履约保证金','本项目履约保证金为无。','履约保证金',''),
(15,'实质性','制作标识雷同','文件制作机器码、创建标识码相同的依本文件视为串通并投标无效。','文件制作机器码、文件创建标识码有相同','文件制作记录'),
(15,'商务','代理服务费计入报价','中标企业承担代理服务费，报价需包含该费。','供应商报价应当包含该项目代理服务费','报价成本说明'),
(25,'实质性','企业名称一致','投标人名称与营业执照一致。','与营业执照一致','营业执照；投标文件'),
(25,'实质性','唯一有效报价','只有一个有效报价。','只有一个有效报价','报价文件'),
(26,'评分','价格评分30分','价格分按评审基准价/投标报价×30计算；没有其他投标报价不能预测真实分数。','投标报价得分=（评标基准价/投标报价）×30 分','报价数据'),
(26,'优惠条件','价格扣除材料','符合小微等适用条件才按项目规则享受20%价格扣除并提供声明及产品明细；不是合同价降20%。','本项目的扣除比例为','中小企业声明函；企业产品明细表'),
(26,'评分','重点与普通参数扣分','▲参数负偏离每项扣2分，普通参数每项扣0.5分，均明确不作为废标处理；保留第29页概括性技术废标条款待专业核对。','不作为废标处理','技术偏差表', '全部技术参数'),
(26,'证据要求','技术参数证据页码','要求证明材料的参数应提交相应截图或证书，并在备注写成品标书具体页码。','证明材料所在标书中的具体页码','技术偏差表；参数证明材料'),
(26,'评分','实施方案3分','编写实施计划、流程、过程管理与进度；不提供不得分。','实施方案（3 分）','实施方案'),
(26,'评分','接口方案5分','提供接口连接方案，按完整性和贴合项目情况评审，最高5分。','接口方案合理性','接口方案'),
(27,'评分','培训方案5分','覆盖操作维护等培训的方式、内容、地点、时间、准备资料和效果。','培训方案（5 分）','培训方案'),
(27,'评分','软件著作权6分','六类相关著作权每项1分上限6分；权利人名称须与申请公司一致，名称需包含指定内容。','版权所有人必须与申请人公司名称完全相符','软件著作权证书'),
(27,'评分','业绩证据组合6分','近三年类似医保项目每项2分上限6分，合同、验收及首款发票组合齐全，主体一致；发票查询打印件盖章。','合同首款发票','销售合同；验收报告；首款发票；发票查验打印件'),
(27,'评分','售后服务5分','对服务方式、现场支持、应急预案评审，最高5分。','售后服务（5 分）','售后方案'),
(27,'评分','延长质保计分','免费质保4、5、6年对应1、2、3分，承诺需企业授权，基础维护要求另见41页。','免费质保时间四年得1 分','质保承诺'),
(29,'实质性','废标附件及冲突优先规则','附件概括技术不符等条件；自述与正文矛盾时以须知和本章正文为准，不应把所有轻微参数负偏离一律判无效。','以第二章“投标人须知”和本章正文部分的规定为准','风险复核记录'),
(33,'商务','所有接口费用','中标方负责所有接口费用，报价和方案须覆盖。','所有接口费用','接口方案；报价范围'),
(40,'技术','医院系统接口与成功经验','与现有平台、HIS、EMR和医护工作站对接；医院现有HIS对接成功经验以验收报告为准。','以项目验收报告文件为准','HIS对接项目验收报告'),
(41,'技术','至少5场培训','为采购人操作人员培训不少于5场次。','培训不少5 场次','培训计划'),
(41,'技术','现场集成测试','提供联调、集成测试、试运行和性能优化。','联调、集成测试和试运行服务','集成测试方案'),
(41,'技术','巡检与报告','巡检包括监控、空间、备份、补丁，重要时期增加巡检并值班，每次全面巡检提交报告。','每次全面巡检服务后','巡检方案；巡检报告'),
(41,'商务','扩容迁移免费保障','医院扩容、迁移和系统升级时派技术人员到场免费保障。','指派技术人员到场免费实施保障','服务承诺'),
(41,'实质性','维护服务基础条件','免费维护36个月；永久7×24技术支持、1小时响应，不能1小时解决或要求到场时4小时到场；不要与延长质保评分混淆。','提供免费维护服务36 个月','售后方案；维护承诺'),
(51,'实质性','按真实产品响应禁止照抄','如实填写所投实际技术指标，照抄复制主要技术指标按无效投标处理。','照抄、复制招标文件主要技术指标要求的按无效投标处理','技术偏差表；产品资料'),
(51,'实质性','偏差表以外承诺','列明偏差之外响应全部要求，须另提供格式自拟承诺，否则被否决。','格式自拟，否则投标将被否决','偏差表以外响应承诺'),
(56,'实质性','信用承诺函固定模板','按模板提供信用承诺函，缺少按未实质响应和无效投标处理。','按此模板提供承诺函','信用承诺函'),
(56,'条件材料','授权签署补充材料','授权代表签署信用承诺函时提供法定代表人授权书。','应提供“法定代表人授权书”','法定代表人授权书'),
(57,'条件材料','中小企业声明适用性','中小微企业按服务模板填报；不属于者无需填写。','不属于的无需填写此项内容','中小企业声明函'),
(60,'条件材料','残疾人声明适用性','仅属于残疾人福利性企业才填写相应声明。','不属于的无需填写此项内容','残疾人福利性单位声明函'),
(61,'条件材料','监狱企业优惠证明','申请相应优惠需省级以上管理部门出具证明扫描件，否则无价格扣除。','否则评审时不予价格扣除优惠','监狱企业证明'),
(62,'材料','反商业贿赂承诺','按模板填写项目名称编号并电子签章。','反商业贿赂承诺书','反商业贿赂承诺书'),
(66,'告知非提交','融资告知函无需附','政府采购合同融资政策告知函无需附进投标文件，不属于必交材料。','无须附到投标文件中',''),
]
for x in H:
    p,c,t,req,a,m,*extra=x
    add(HN,p,c,t,req,a,m,scope=extra[0] if extra else '全部')

S=[
(44,'范围','三个标段数量','N1智慧黑板127台、N2电子白板31台、N3触控一体机105台；材料与响应须限定所投标段。','N1 标段的采购内容为','投标标段选择；产品清单'),
(5,'资格','不接受联合体及分包','不接受联合体，不允许分包。','本项目不接受联合体投标，不允许分包','企业承诺'),
(34,'资格','主体材料','企业提供有效营业执照副本及2023年企业年报；其他主体按对应路径提交，加盖公章。','2023 年企业年度报告书','营业执照；2023企业年报'),
(34,'资格','财务材料替代路径','提供2023年度审计报告及规定报表，或开标前三个月内银行资信证明；成立不足一年有例外路径。','开标时间前三个月内资信证明','审计报告及报表或银行资信证明'),
(34,'资格','履约能力承诺','提交设备与专业技术能力承诺，格式自拟。','设备和专业技术能力的承诺','履约能力承诺'),
(35,'资格','社保月份条件','2024年5、6、7月内至少1个月的缴费证明，五险一金任一项且可查询；免缴提供证明。','2024 年5、6、7 月','社保缴费证明或免缴证明'),
(35,'资格','纳税期间条件','2024年1至6月内至少1个季度纳税或完税证明，带征收机构印章；免税提供证明。','至少1 个季度','纳税证明或免税证明'),
(35,'资格','信用记录组合','声明无重大违法，并提供指定网站信用记录和近三年无行贿截图，查询期间在公告至截止之间。','投标人书面声明函','书面声明；信用报告或完整截图；无行贿查询截图'),
(35,'条件材料','代表身份与社保','法人亲自参加提交本人身份证；授权代表须在投标人社保名单中并提供授权委托书。','被授权人必须在投标人提供的社保机构','身份证；授权委托书；社保名单'),
(36,'资格','信用承诺上报截图','提供榆林信用平台信用承诺书及网上上报截图，内容可辨且盖章。','网上上报截图','榆林信用承诺书；上报截图'),
(36,'资格','关联关系承诺','同一负责人或直接控股管理关系限制，提交关系关联承诺书。','投标人企业关系关联承诺书','关系关联承诺书'),
(36,'资格','纸质寄出凭证','纸质版响应文件截止前寄出，投标文件中附邮寄回执盖章扫描件。','邮件寄出证明材料','纸质文件邮寄回执'),
(37,'实质性','文件格式与项目一致','封面、投标函、授权书与项目名称、编号和所投标段一致。','与所投项目名称、项目编号、标段','封面；投标函；授权书'),
(37,'实质性','唯一报价及完整清单','报价唯一、限价内，开标一览表与分项报价大写总价一致，清单不得缺项。','分项报价表包含采购全部内容，无缺项','开标一览表；分项报价表'),
(37,'实质性','三类承诺','接受质量安全、反商业贿赂及电子纸质一致承诺，未承诺无效。','未作出承诺的按无效投标处理','质量安全承诺；反贿赂承诺；电子纸质一致承诺'),
(37,'实质性','星号参数及证明一致','★参数不接受负偏离，逐项响应，实际响应与证据按原文例外核对。','★参数不接受负偏离','技术指标偏离表；参数证明'),
(38,'待确认冲突','普通参数负偏离原文疑义','跨页原文出现“无负偏离情况≤10%”措辞，不能擅自修成允许10%负偏离，需提出澄清。','现无负偏离情况≤10%','条款澄清记录'),
(38,'实质性','节能与3C认证','电脑、液晶显示器节能证书需有效且覆盖所投型号；并列3C认证，未提供无效。','3C 强制认证证书','节能认证证书；3C证书'),
(38,'实质性','商务合同响应','交货、质保、付款、验收等商务合同条款明确响应。','交货期、质保期、付款','商务合同条款响应'),
(39,'评分','价格50分','按基准价/评审报价×50计算；全部小微产品适用20%评审价扣除，不是合同价折扣。','评审价格=投标报价×（1-20%）','报价；中小企业声明'),
(39,'评分','重点参数20分分支','智慧黑板/触控▲5项与电子白板▲8项的基准、加扣分不同，应按所投标段计算。','电子白板▲参数8 项','技术指标偏离表；证明材料'),
(39,'实质性','三角参数不得漏答','▲参数未全部响应按无效投标处理；不得等同所有负偏离均无效。','▲参数未全部响应按无效投标处理','完整参数响应表'),
(39,'评分','来源渠道3分','销售/代理协议或原厂授权等合法来源证据，按覆盖比例评分，需标明比例。','所有产品全部提供的得3 分','合法来源证明'),
(40,'评分','质量保证4分','质量方案覆盖性能、备件计划、寿命与效果，并满足完整性和可实施性。','质量保证方案','质量保证方案'),
(40,'评分','供货实施4分','供货物流、安装调试和应急措施按完整性和可实施性评审。','供货及物流运输、安装及调试','供货实施方案'),
(41,'评分','人员保障2分','提供组织管理、技术人员投入及岗位职责方案。','专业技术人员投入、岗位职责制度','人员保障方案'),
(41,'评分','培训2分','培训目的计划、内容效果按文件评审。','培训目的','培训方案'),
(41,'评分','环保产品2分','适用品目提供有效中国环境标志认证，1类产品1分最高2分。','提供一种产品的认证证书得1 分','中国环境标志产品认证'),
(42,'评分','售后服务3分','售后覆盖维修应对、质保范围、人员配置、日常维护及响应时间。','故障维修及应对措施','售后服务方案'),
(42,'评分','原厂质保加分4分','基础质保3年得1分，每增加1年原厂质保加1分，最高4分。','每增加一年原厂质保得1 分','原厂质保承诺'),
(42,'评分','业绩合同与发票4分','2021年1月1日以来类似项目，完整合同和任意一张对应销售发票均需提供；合同含所投核心产品。','两种证明材料同时提供方可得分','完整业绩合同；对应销售发票'),
(42,'评分','客户质量好评2分','对应合格业绩且购买单位盖章的货物质量好评，每份1分最高2分。','由货物购买单位加盖公章','客户质量好评证明'),
(70,'实质性','全新国产原装','全部硬件应全新未拆封国产原装，不得假货、水货、翻新。','国产原装合格产品','产品资料；质量承诺'),
(70,'证据要求','参数附件编排','★参数证据、▲正偏离证据放偏离表后并按清单标序号。','附于投标文件《技术指标偏离表》后','参数证明材料'),
(70,'证据要求','来源附件编排','合法来源证据附供货服务方案并按采购清单标明序号。','附于投标文件《供货服务方案》中','来源证据清单'),
(71,'技术','培训免费','免费提供安装、应用、维护和简单维修培训。','供货商免费给使用单位技术管理人员','培训计划'),
(71,'范围','行业为工业','中小企业划型行业类别为工业；不能沿用医院软件项目行业。','行业类别为：工业','中小企业声明函'),
(74,'商务','到货期限30日','合同签订后30日内到指定地点，随后初验和安装调试，不能改成接口完成后起算。','从合同签订后的30 日内','进度计划；期限承诺'),
(75,'商务','付款80和20','全部验收合格付80%，年底付剩余20%。','全部验收合格后付80%','商务响应'),
(76,'商务','质保及维修响应','基础质保3年，故障24小时响应、48小时免费修复；不能修复按同意更换。','48 小时内免费完成修复','原厂质保；售后承诺'),
(77,'商务','半年维护','质保期每6个月全面保养检修一次，费用由供货方承担。','每六个月派专业技术人员','巡检维护计划'),
(77,'商务','软件终身免费升级','所用软件终身免费升级。','软件终身免费升级服务','软件升级承诺'),
(82,'实质性','资格文件逐页电子签章','完整资格材料逐页电子签章，缺项无效。','逐页电子签章','资格响应文件'),
(82,'实质性','四类指定格式','授权书、声明、关系承诺、信用承诺按指定附件格式填写。','须按下文给定附件格式填写','四类资格模板'),
(82,'条件材料','法人到场免授权书','法人亲自参加可免授权委托书，但提供本人身份证正反面。','可不提供法定代表人授权委托书','法人身份证正反面'),
(97,'待确认冲突','技术表注与评分冲突','响应表注写本项目技术参数不接受负偏离，与39页允许部分▲负偏离扣分存在范围冲突，应保留两处并澄清。','本项目技术参数不接受“负偏离”','专业澄清记录'),
(97,'证据要求','技术指标表字段','按项目给定字段填写产品、型号、招标参数、实际响应、偏离、说明及佐证资料，保留原序号。','投标文件技术参数响应情况','技术指标偏离表'),
(97,'证据要求','正偏离证据','正偏离需证明，证据不能证明优于或满足时不予加分。','正偏离的需提供佐证材料予以证明','正偏离证明'),
(108,'条件材料','优惠声明非普遍资格','小微及残疾人等按适用情形声明，未按格式提供不能享受优惠，不应一律判资格不合格。','不能享受招标文件','优惠声明材料'),
(6,'程序','电子提交与解密','截止前提交SXSTF、在线签到；解密指令后30分钟内完成解密。','发出解密指令后30 分钟内','电子文件；签到解密记录'),
]
for x in S: add(SX,*x)
add(HN,14,'程序','历史投标截止时间','原文件截止时间为北京时间2025年6月26日09:30；这是历史样本，不应改成当前年份。','2025年6 月26 日09时30分','提交时间核对')
add(HN,14,'商务','付款50和40和10','签约预付50%，验收合格付40%，质保期满付10%；按各阶段开票和到账条件执行。','合同总金额的50%','商务响应')
add(SX,3,'项目','三包预算上限','N1为4064000元，N2为651000元，N3为2667000元；各包预算与最高限价相同。','预算金额：N1','分标段报价')
add(SX,3,'待确认冲突','公告采购包产品名称倒置','公告预算段写N1智慧黑板、N2电子白板；同页采购需求段把两者倒置。第44页及清单按N1智慧黑板、N2电子白板；需澄清，不静默覆盖。','N1 标段的采购内容为：电子白板一批','标段产品澄清记录',related=[(44,'N1 标段的采购内容为：智慧黑板127 台')])
add(SX,3,'待确认冲突','30日履行范围不同','公告要求签约30日内完成供货安装调试，而合同第74页说30日内到货、之后初验安装；应澄清是否须30日内全部完成。','自合同签订之日起30 日内完成供货、安装及调试','期限澄清记录',related=[(74,'从合同签订后的30 日内')])
add(SX,6,'程序','历史投标截止时间','原文件截止及开标时间为北京时间2024年7月17日09:30；不将历史年份替换为当前。','2024年7月17日上午9时30分','提交时间核对')
add(SX,22,'程序','纸质和U盘份数','资格及商务技术纸质文件各3份，签章PDF版U盘3份；网上递交不能替代寄出要求。','签章后PDF 版文件一式3 份','纸质资格文件；纸质商务技术文件；PDF版U盘')
add(SX,22,'资格','寄出先于电子提交','纸质文件须截止前且电子投标递交前寄出，邮寄回执附电子资格资料，否则资格不予通过。','在电子投标文件递交前','邮寄回执')

# Add cross-references to known tensions instead of silently choosing a rule.
for r in requirements:
    if r['title']=='重点与普通参数扣分':
        r['references'].append(dict(source_id=HN,pdf_page=29,printed_page=29,anchor='明显不符合技术规格、技术标准的要求'))
    if r['title']=='技术表注与评分冲突':
        r['references'].append(dict(source_id=SX,pdf_page=39,printed_page=37,anchor='每有一项负偏离扣5 分'))

def tech_record(sid, text, refs, product, local_no, heading):
    text=text.strip()
    if len(norm(text))<5:return
    prefix='HN' if sid==HN else 'SX'
    rid=f'{prefix}-T{sum(r["source_id"]==sid and r["origin"]=="technical_inventory" for r in requirements)+1:03d}'
    marker='★' if '★' in text[:15] else ('▲' if '▲' in text[:15] else '')
    requirements.append(dict(id=rid,source_id=sid,category='技术参数',title=f'{product} {heading} {local_no}'.strip(),
      requirement=text,materials=[],condition='所投标段包含该产品或模块',consequence='按本项目评分及实质性条款联合核对',scope=product,
      references=refs,review_status='原文清单已定位，语义与复合条件待专业复核',origin='technical_inventory',marker=marker,
      response_status='待提供企业材料',supplier_response='',supplier_evidence='',deviation='待核实'))

# Shaanxi: extract actual table cells, keep page continuations attached to the
# preceding item. Do not split decimal measurements into numbered requirements.
doc=fitz.open(ROOT/'sources/shaanxi-equipment.pdf')
active_product=''; heading=''; current=None; products=[]
for n in range(45,70):
    p=doc[n-1]
    for t in p.find_tables().tables:
        for row_idx, row in enumerate(t.extract()):
            if len(row)!=4 or not row[2] or norm(row[2])=='技术参数':continue
            serial,name,body,qty=row
            if name and norm(name) and serial and re.fullmatch(r'\d+',norm(serial)):
                if current:
                    tech_record(SX,**current);current=None
                active_product=norm(name);heading=''
                products.append(dict(product=active_product,sequence=norm(serial),quantity=norm(qty),pdf_page=n))
            for line in body.splitlines():
                line=line.strip()
                if not line:continue
                if re.match(r'^[一二三四五六七八九十]+[、.．]',line):
                    if current:tech_record(SX,**current);current=None
                    heading=line;continue
                m=re.match(r'^(\d{1,3})[.、．](?!\d)',line)
                ref=dict(source_id=SX,pdf_page=n,printed_page=n-2,table_row=row_idx+1,anchor=line[:90])
                if m:
                    if current:tech_record(SX,**current)
                    current=dict(text=line,refs=[ref],product=active_product,local_no=m.group(1),heading=heading)
                elif current:
                    current['text']+='\n'+line
                    if n not in [r['pdf_page'] for r in current['refs']]:current['refs'].append(ref)
                else:
                    current=dict(text=line,refs=[ref],product=active_product,local_no='未编号',heading=heading)
if current:tech_record(SX,**current)

# Henan narrative numbered features, with headings retained. Rules in the final
# table are added separately using table rows.
heading='';current=None
for n in range(33,40):
    raw=PAGES[HN][n-1]['raw_text']
    if n==33:raw=raw.split('一.本项目建设的具体需求如下：',1)[-1]
    if n==39:raw=raw.split('序号\n规则名称\n规则描述',1)[0]
    raw=re.sub(r'^\d+\s*\n','',raw)
    for line in raw.splitlines():
        line=line.strip()
        if not line:continue
        h=re.match(r'^(\d{1,2})\.(?!\d)(.+)$',line)
        m=re.match(r'^(\d{1,3})[）)]',line)
        if h:
            if current:tech_record(HN,**current);current=None
            heading=line;continue
        if m:
            if current:tech_record(HN,**current)
            current=dict(text=line,refs=[dict(source_id=HN,pdf_page=n,printed_page=n,anchor=line[:90])],product='医保智能管理系统',local_no=m.group(1),heading=heading)
        elif current:
            current['text']+='\n'+line
            if n not in [r['pdf_page'] for r in current['refs']]:current['refs'].append(dict(source_id=HN,pdf_page=n,printed_page=n,anchor=line[:90]))
if current:tech_record(HN,**current)
doc=fitz.open(ROOT/'sources/henan-software.pdf')
for n in [39,40]:
    for t in doc[n-1].find_tables().tables:
        for row in t.extract():
            if len(row)==3 and re.fullmatch(r'\d+\.',norm(row[0])):
                txt=' '.join(x or '' for x in row)
                tech_record(HN,txt,[dict(source_id=HN,pdf_page=n,printed_page=n,anchor=norm(row[1]))],'医保规则库',norm(row[0]),'控费规则')

# Lot scope is part of the identity: repeated names such as 白板软件 do not
# authorize sharing a response or a quantity across the three procurement lots.
for r in requirements:
    if r['origin']=='technical_inventory' and r['source_id']==SX:
        pn=r['references'][0]['pdf_page']
        r['lot']='N1' if pn<=51 else ('N2' if pn<=60 else 'N3')
        r['scope']=r['lot']+' / '+r['scope']
    else:r['lot']='单包' if r['source_id']==HN else '按所投标段'
    if r['category'] in ['评分','优惠条件']:
        r['condition']='申请对应评分或优惠时适用，非全部供应商统一资格材料'
    elif r['category']=='条件材料':
        r['condition']='按本条指定身份、阶段或替代路径适用'
    elif r['category']=='告知非提交':
        r['condition']='仅政策告知，无需附入投标文件'
    elif r['category']=='履约阶段':
        r['condition']='中标后按本项目规定阶段核验，不作为投标时默认必交'
    if r['origin']=='technical_inventory':
        # Only name evidence explicitly requested inside this particular clause.
        # General proof rules remain on their own curated records.
        for label in ['检测报告','功能证明材料','产品彩页','官网截图','第三方检测','厂家确认']:
            if label in norm(r['requirement']):r['materials'].append(label+'（按该参数原文范围）')

materials=[]
for r in requirements:
    for material in r['materials']:
        k=(r['source_id'],material)
        existing=next((m for m in materials if (m['source_id'],m['material'])==k),None)
        if existing:existing['requirement_ids'].append(r['id']);continue
        materials.append(dict(id=f'M{len(materials)+1:03d}',source_id=r['source_id'],material=material,requirement_ids=[r['id']],
           condition=r['condition'],category=r['category'],source_pages=[r['references'][0]['pdf_page']],
           availability='未提供企业材料，不能判断齐备',supplier_file='',notes='按关联要求判断适用条件；不得把评分材料一律当资格必交材料'))
for m in materials:
    rr=[r for r in requirements if r['id'] in m['requirement_ids']]
    m['source_pages']=sorted(set(p['pdf_page'] for r in rr for p in r['references']))
    m['requirements']=[r['requirement'] for r in rr]

templates=[
 dict(id='HN-F01',source_id=HN,name='商务偏差表',pdf_pages=[50],printed_pages=[50],columns=['序号','招标文件章节及条款号','投标文件章节及条款号','偏差说明'],notes='原表字段保留；项目辅助列不写入原始模板。'),
 dict(id='HN-F02',source_id=HN,name='技术偏差表',pdf_pages=[51],printed_pages=[51],columns=['序号','名称','技术参数及要求/招标技术要求','技术参数及要求/投标技术指标','对招标文件偏差','偏差说明'],notes='按实际产品填写；不得自动预填无偏差；报价、证据和承诺均未提供。'),
 dict(id='SX-F01',source_id=SX,name='技术指标偏离表',pdf_pages=[97,98],printed_pages=[95,96],columns=['序号','产品名称','型号','招标文件技术参数需求','投标文件技术参数响应情况','偏离情况','偏离说明','佐证资料说明（如有）'],notes='应按所投标段选择产品，保留产品和原序号；负偏离规则存在跨章节冲突。'),
 dict(id='HN-F03',source_id=HN,name='分项报价一览表',pdf_pages=[48],printed_pages=[48],columns=['序号','名称','规格/型号','制造商','品牌','单位','数量','单价','合计','备注'],notes='未提供企业报价，数值留空。'),
 dict(id='SX-F02',source_id=SX,name='分项报价表',pdf_pages=[96],printed_pages=[94],columns=['序号','产品名称','品牌','型号','制造厂商','制造厂商是否为小微企业','数量','单价','合计'],notes='品牌和型号分列，保留小微制造商字段；金额单位元、保留两位小数，完整按采购清单顺序填写。'),
]

issues=[
 dict(id='I01',source_id=HN,pages=[26,29],issue='技术参数扣分与概括性废标条款',handling='按正文明确扣分规则记录，同时保留明显不符技术规格的附件条款。不得把普通负偏离自动升级为无效。',status='待专业复核'),
 dict(id='I02',source_id=SX,pages=[39,70,97],issue='▲负偏离扣分与响应表注不接受负偏离',handling='保留两种后果和适用范围，需向采购方澄清，不能默选一种。',status='待澄清'),
 dict(id='I03',source_id=SX,pages=[37,38],issue='“无负偏离情况≤10%”原文疑义',handling='忠实保留原文，不替作者改成负偏离比例≤10%。',status='待澄清'),
 dict(id='I04',source_id=HN,pages=[8,9,25,55,56],issue='资格材料一般清单与信用承诺替代机制',handling='区分投标资格环节的承诺替代与中标后原件核验，不标注全部材料必须随投标提交。',status='已标注条件'),
 dict(id='I05',source_id=HN,pages=[27,41],issue='免费维护36个月与4至6年质保评分',handling='基础服务条件和可选延长质保加分分开，延长承诺需企业批准。',status='已分开建模'),
 dict(id='I06',source_id=SX,pages=[97],issue='PDF页序与印刷页码相差2页',handling='同时保存PDF第97页和印刷第95页，导出后的投标成品页码仍须重算。',status='已核对'),
 dict(id='I07',source_id=SX,pages=[3,44],issue='N1和N2产品名称在公告内部和清单之间倒置',handling='分别保留预算段、公告采购需求段和第四章清单，标记暂按第四章整理的作用域，不据此作投标定论。',status='待澄清'),
 dict(id='I08',source_id=SX,pages=[3,74],issue='30日内完成全部安装调试与30日内到货后再安装的范围差异',handling='保留起算点、时限和动作范围，要求确认最终履约口径。',status='待澄清'),
]
overview=dict(version='0.1',revision=2,created_date='2026-11-05',annotation_status='来源定位标准样本，未经独立招投标专家复核',
  scope='两份历史公开原始招标文件；不含后续更正、实际企业资料或真实投标响应；不用于当前项目投标',
  counting='人工整理记录按任务/条款组计；技术清单按原始编号条目计，复合条款尚未全部原子化；不能把记录总数当成全部法律义务数。',
  curated_count=sum(r['origin']=='curated' for r in requirements),technical_count=sum(r['origin']=='technical_inventory' for r in requirements),
  sources=[dict(**v,pages=len(PAGES[k])) for k,v in SOURCES.items()])
bundle=dict(metadata=overview,requirements=requirements,materials=materials,response_templates=templates,issues=issues,products=products)
out=DATA/'standard_samples.v0.1.json';out.write_text(json.dumps(bundle,ensure_ascii=False,indent=2)+'\n')
print(json.dumps({**{k:v for k,v in overview.items() if k.endswith('count')},'materials':len(materials),'templates':len(templates),'requirements_by_source':{s:sum(r['source_id']==s for r in requirements) for s in SOURCES},'output':str(out)},ensure_ascii=False))
