from pathlib import Path
import json,html

ROOT=Path(__file__).resolve().parents[2]
OUT=ROOT/'outputs/01a1aa44-9102-79b0-9f1a-f4a2b2d978cb'
DATA=ROOT/'research/product/roadmap.v0.1.json'

stages=[
 dict(id='M0',name='锁定范围与样本',days='第1个工作日',status='待开始',goal='把第一版变成可检查的编制任务。',
  tasks=['首个案例使用河南软件标书第51页技术偏差表，确认6个原始字段；先选3条做纵向闭环，再扩到已整理的85个原编号技术条目。',
         '建立明确标注为合成的企业产品资料，覆盖有证据、缺证据、型号不一致、参数不满足四种情况；不生成冒充真实资质的资料。',
         '核对Claim现有代码可复用的上传、文档浏览、证据定位和存储能力，形成接口与复用清单；目前尚未检查Claim代码。',
         '把字段、状态及用户确认规则写入原型规格。以响应表编制与交付为核心，证据核对作为其中的能力。'],
  outputs=['V0.1范围说明','河南原表字段映射','合成企业资料与预期结果','Claim复用评估清单'],
  acceptance=['每个演示输入都有明确来源、用途和预期状态。','明确哪些是招标要求、哪些是企业事实、哪些是用户承诺。'],
  gate='样本和原表范围清楚后进入M1；Claim代码未取得时，先定义接口继续原型。'),
 dict(id='M1',name='建立可追溯的数据链',days='第2至3个工作日',status='待开始',goal='让模型建议的每一行都有可靠出处。',
  tasks=['将现有OCR脚本封装为后台任务；保存进度、失败原因与检查点，按文件内容和解析配置复用缓存，支持按页重跑。',
         '为文档版本、物理页、识别区域、原文片段建立稳定ID；印刷页码与PDF页序分开保存。页码和来源链接由程序根据ID解析。',
         '模型返回候选要求及原文片段ID；程序检查ID、原文匹配、字段类型和必填项。无法绑定来源的候选进入待确认队列。',
         '保留原始识别内容、规范化文本及变更记录。数学符号等价转换与l/1等疑似识别错误分开处理。',
         '保留跨章节冲突，支持用户确认拆分、合并与归属；按原编号检查技术条目覆盖，避免用摘要条数代替完整清单。'],
  outputs=['文档与要求数据模型','OCR任务接口和缓存','带原文定位的要求预览','来源校验与错误队列'],
  acceptance=['测试样本中，所有显示为已绑定的引用都能定位到实际文档区域。','原页序97与印刷95能正确区分；未知页码保持待确认。','未知区域ID、改写后无法匹配的短摘、解析失败均有明确状态。','已有85项技术清单作为回归参考，条目缺失或拆分不同能被发现；不宣称已抽完全部原子义务。'],
  gate='出处不能稳定绑定时，先完善解析或缩小范围；候选保持待确认，不进入已确认结果。'),
 dict(id='M2',name='跑通一张表的编制',days='第4至6个工作日',status='待开始',goal='做出可以操作的第一条端到端链路。',
  tasks=['后端串接导入、要求提取、企业事实提取、匹配、校验和草稿保存；保持工具接口与模型运行器分离。',
         '企业事实带上主体角色、产品型号、数值、单位、适用范围及出处；模型先提取事实，程序处理明确的一致性与缺失检查。',
         '先完成3条要求的端到端编制，再扩展到河南样本。实际响应必须引用企业资料或用户明确输入的事实。',
         '实现三个页面：导入页面、响应表编辑页面、复核与导出页面。编辑页为主，点行展开原文和企业资料。',
         '支持编辑响应草稿、补充资料、选择偏差状态与保存版本；没有企业依据的字段显示待补充。'],
  outputs=['可运行的单表原型','企业事实与响应行映射','三页基础界面','可保存和恢复的编制草稿'],
  acceptance=['从导入合成资料到编辑、保存、重新打开响应表可完整操作。','每项企业能力陈述都能指向资料或用户确认的输入。','缺材料与已有材料不一致显示为不同状态；条件不明确时进入待确认。','招标参数与企业实际参数分栏，未填写行不默认标成无偏差。'],
  gate='第6个工作日的目标是可操作单表演示；这时的演示不代表原表导出保真和真实业务验证均已完成。'),
 dict(id='M3',name='加入补件与变更闭环',days='第7至9个工作日',status='待开始',goal='让Agent能根据结果推进任务并维护已有编制。',
  tasks=['用一个持久化状态机协调解析、提取、匹配、校验、待确认、编制和导出工具；记录每一步的输入、输出和失败原因。',
         '根据缺口选择下一步：请求补资料、重新识别某页、重新匹配证据或提交用户确认。模型输出失败采用有限重试，仍失败则保留待确认。',
         '记录要求、事实、证据和响应行的依赖关系；更新一份材料时，只重算受影响的行，并保留无关的人工编辑。',
         '企业资料或用户承诺发生变化后，受影响行的旧确认失效，进入待复核。',
         '按项目原文处理条件：投标人和制造商角色分开，授权与例外条件单独记录。金额、期限、单位、型号、评分档位用明确规则校验。'],
  outputs=['可续跑的Agent任务状态','补件与局部重算','资料版本和确认记录','规则检查与复核提示'],
  acceptance=['缺验收报告及发票查验结果时，能指出两项缺失；补齐后正确更新相关状态。','按相应条款识别主体或型号不一致，不将已存在但不匹配的材料笼统当作未上传。','基础36个月与加分所需6年分别记录；六年得3分不混成三年。','变更证据后，相关确认变为待复核；未受影响的用户编辑保持。','流程可中断恢复，失败或信息不足不显示为已核验。'],
  gate='核心错误案例在冻结验收样本上处理正确后，进入导出和跨模板回归；这些是目标，不是当前已达到的结果。'),
 dict(id='M4',name='验证原表导出与第二种模板',days='第10至12个工作日',status='待开始',goal='把可编辑草稿变成可继续使用的文件。',
  tasks=['生成可编辑的Word响应表草稿，按原件的字段、列序、编号和合并表头组织；出处、内部检查状态等辅助列留在工作区。',
         '区分草稿导出与确认版本导出。项目名称、编号、未完成项以及需要用户处理的签章位置均有明确提示。',
         '渲染检查长文本换页、重复表头、列宽和段落，导出后能在常用Word编辑环境继续修改。',
         '用陕西8列技术指标偏离表进行第二模板回归，确认字段与映射不是写死为河南6列。',
         '保留既有44题标准与原始结果；新增编制、来源和变更验收集单独版本化。另准备未参与调试的同类样本作泛化抽查。'],
  outputs=['河南6列与陕西8列导出样本','原表字段映射配置','导出预检与版本记录','回归对比报告及已知限制'],
  acceptance=['两套样本的列序、编号、表头关系和正文均能正确导出，无缺列、错行或截断。','导出内容与用户确认版本一致，重新打开可编辑。','已知冲突、缺少必填事实或失效确认在导出预检中可见。','陕西作为跨模板回归，不宣称为未见过的独立测试集；泛化抽查另用新样本。'],
  gate='原表结构或内容仍错位时，先修复相应模板；完整Word编制效果通过检查后才作为已验证能力展示。'),
 dict(id='M5',name='真实试用与参赛交付',days='第13至15个工作日，用户排期另计',status='待开始',goal='判断它是否值得独立成产品。',
  tasks=['邀请3位实际承担信息化投标编制的人做探索性试用，由用户安排联系或提供受访人；当前未开展访谈。',
         '使用获得授权并脱敏的真实招标文件、企业产品资料和实际响应表，比较手工与原型的同等编制任务。',
         '记录完成可审阅响应表的时间、错填漏项、错误承诺、引用问题、人工修改次数和导出文件可用性。',
         '询问最希望保留的步骤、愿意在下一个项目继续使用的理由，以及具体愿意付费的交付物；口头意愿与实际试点分开记录。',
         '整理可运行项目、环境和模型版本、合成演示资料、演示视频、复现说明与限制。按届时官方投稿要求核对提交材料。'],
  outputs=['探索性试用记录','原型对手工流程的观察数据','参赛演示与复现包','独立产品或Claim场景模块的下一步决策'],
  acceptance=['至少能完整展示导入、出处定位、缺口提示、补件重核、人工确认与原表导出。','试用记录将观察结果、用户意见和产品推断分开，保留不满意与失败情况。','3人的试用只作为探索性证据，不宣称已验证市场规模或付费需求。','未获得真实用户资料时，参赛演示继续使用合成资料，商业定位保持待验证。'],
  gate='若价值主要是原表编制与交付，推进独立产品试点；若主要是证据判断，评估Claim场景模块；若未观察到明确节省，重新收敛范围。')
]

data={
 'title':'投标响应表Agent开发路线图','version':'0.1','date':'2026-11-05','status':'计划，尚未开始应用开发',
 'decision':'先验证技术响应表编制与交付这一小闭环，独立商业定位待真实试用判断。',
 'target_user_hypothesis':'承担软件或信息化投标响应表编制的售前、投标编制人员。',
 'estimate':'按单人持续开发估算10至15个工作日；以下按15个工作日排布，用户试用排期、获取真实资料和额外模型适配时间另计。以阶段验收为推进依据。',
 'first_delivery':'一份能编辑、核对出处、补件更新并按原表字段导出的河南技术偏差表。',
 'existing':{'completed':['两份公开标书及492条来源定位标准记录','181页专用OCR与原始区域结果','44题固定评测及OCR前后对比','5套原表字段和现有响应工作表','7款国内外产品的定位证据补充'],
             'not_yet_verified':['真实企业产品资料的抽取与映射','可操作的编制界面与补件流程','Word原表导出及长表分页','真实编制人员的节时效果与付费需求','Claim代码的实际可复用部分']},
 'baseline':{'ocr_pages':181,'ocr_regions':1813,'ocr_tables':63,'ocr_text_qa':'26/30','native_text_qa':'27/30','synthetic_material_qa':'1/4','automatic_candidates':121,'quotes_found_on_declared_page':59,
             'meaning':'OCR已经跑通，当前2B的业务判断与引用仍不稳定；产品必须保留出处、明确状态和用户确认。'},
 'stages':stages,
 'architecture':{
   'frontend':['导入页面：文件、解析进度、失败与续跑','响应表编辑页：逐条要求、实际参数、草稿、偏差、待补充项；行详情显示原文和证据','复核导出页：未完成项、版本、导出预览和文件'],
   'backend':['封装已有Python解析和推理脚本','保存项目、文档版本、要求、企业事实、响应行、任务与确认记录','提供解析、提取、匹配、规则检查、草稿和导出工具接口'],
   'agent':'一个持久化任务状态机按结果调用工具；界面展示正在处理什么以及下一步需要什么。复杂多Agent协作在出现明确需求后再评估。',
   'reuse':'M0检查Claim仓库后决定复用；若有适合的上传、证据浏览或存储能力，优先通过明确接口接入。',
   'model_policy':'原型先固定本轮已测MiniCPM-OCR 1.0 F16与MiniCPM5-2B配置，保留适配接口。若字段抽取过不了阶段验收，再做同样本模型对照或收窄输入范围，分别记录质量、耗时与内存。'},
 'data_contract':[
   {'object':'文档与片段','fields':'文档版本、内容哈希、PDF页序、印刷页码、区域ID、坐标、原文与规范化记录'},
   {'object':'要求','fields':'原编号、要求原文、类型、适用条件、主体角色、证明材料、评分或后果、来源片段ID'},
   {'object':'企业事实','fields':'企业/制造商/权利人角色、产品型号、数值与单位、适用范围、证据片段ID'},
   {'object':'响应行','fields':'原表行与字段、要求ID、企业事实ID、模型草稿、用户编辑、偏差、检查状态、确认版本'},
   {'object':'任务与变更','fields':'阶段、输入版本、状态、检查点、失败原因、受影响行与导出版本'}],
 'state_rules':[
   '材料齐备仅表示所需材料已有对应记录，不等于文件真实、资格合格或最终合规。',
   '要求适用且缺少相应资料为缺材料；已提供但按该条款主体或型号不符为信息不一致；例外、条件或识别不明确为待确认。',
   '资料更新导致相关事实与用户确认需要复核；确认过的旧版本不会自动替新版本背书。',
   '响应偏差由实际事实和用户确认形成；未证实的能力保留待补充。'],
 'next_session':['完成M0范围与合成样本清单','定义文档片段、要求、事实、响应行的最小数据接口','从已有OCR缓存生成3条带来源的编制预览，先验证数据链'],
 'sources':[
   {'title':'产品定位证据与切口选择','path':'投标产品定位-证据与切口选择.html'},
   {'title':'OCR补测对比报告','path':'MiniCPM-OCR补测对比报告.html'},
   {'title':'标准样本与模型评测','path':'投标标准样本与模型评测.xlsx'},
   {'title':'河南原始技术偏差表 PDF第51页','path':'../../research/sources/henan-software.pdf#page=51'}]
}
DATA.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n')
e=lambda x:html.escape(str(x))
lis=lambda xs:'<ul>'+''.join('<li>'+e(x)+'</li>' for x in xs)+'</ul>'
stage_cards=''
for s in stages:
 stage_cards+=f'''<details id="{s['id']}" {'open' if s['id']=='M0' else ''}><summary><span class="code">{s['id']}</span> {e(s['name'])}<span class="when">{e(s['days'])}</span></summary><div class="detail"><p><b>目标：</b>{e(s['goal'])}</p><h3>要做的事</h3>{lis(s['tasks'])}<div class="two"><div><h3>阶段产物</h3>{lis(s['outputs'])}</div><div><h3>验收标准</h3>{lis(s['acceptance'])}</div></div><p class="gate"><b>推进条件：</b>{e(s['gate'])}</p></div></details>'''
timeline=''.join(f'<a href="#{s["id"]}" onclick="document.getElementById(\'{s["id"]}\').open=true"><span>{s["id"]}</span><b>{e(s["name"])}</b><small>{e(s["days"])}</small></a>' for s in stages)
contracts=''.join('<tr><td>'+e(x['object'])+'</td><td>'+e(x['fields'])+'</td></tr>' for x in data['data_contract'])
source_links=' · '.join('<a href="'+e(x['path'])+'">'+e(x['title'])+'</a>' for x in data['sources'])
body=f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{data['title']}</title>
<style>body{{font:16px/1.75 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;color:#172b4d;background:#f5f7fb;margin:0}}main{{max-width:1180px;margin:auto;padding:34px 24px 80px}}h1{{font-size:30px;line-height:1.4}}h2{{font-size:22px;margin-top:32px}}h3{{font-size:17px}}p{{margin:10px 0}}a{{color:#245ab4}}section,details{{background:white;border:1px solid #dce3ed;border-radius:9px;margin:16px 0}}section{{padding:20px 24px}}.muted,small{{color:#52647a}}.scope{{border-left:5px solid #245ab4}}.two{{display:grid;grid-template-columns:1fr 1fr;gap:24px}}.timeline{{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin:20px 0}}.timeline a{{background:#eff3f8;border:1px solid #dce3ed;border-radius:8px;padding:16px;text-decoration:none;display:flex;flex-direction:column;gap:5px}}.timeline a span,.code{{font-size:12px;font-weight:700;color:#245ab4}}summary{{cursor:pointer;padding:18px 20px;font-weight:700}}.when{{float:right;font-size:13px;font-weight:400;color:#52647a}}.detail{{padding:0 24px 22px}}li{{margin:7px 0}}.gate{{padding:14px;background:#fff4d6;border-radius:6px}}table{{width:100%;border-collapse:collapse;font-size:14px}}th,td{{padding:12px;border-bottom:1px solid #dce3ed;text-align:left;vertical-align:top}}th{{background:#263b60;color:white}}.scroll{{overflow:auto}}.state{{padding:14px;background:#eff3f8;border-radius:6px}}@media(max-width:750px){{main{{padding:20px 12px}}h1{{font-size:26px}}.two{{grid-template-columns:1fr}}.timeline{{grid-template-columns:1fr 1fr}}section{{padding:16px}}summary{{padding:15px}}.when{{float:none;display:block;margin-top:5px}}.detail{{padding:0 16px 18px}}}}@media print{{details .detail{{display:block}}.timeline a{{break-inside:avoid}}}}</style>
<main><p class="muted">{data['date']} · V0.1开发计划 · 相对工作日排布</p><h1>{data['title']}</h1><section class="scope"><p><b>第一版交付：</b>{e(data['first_delivery'])}</p><p>用户导入招标文件与企业产品资料，在一张响应表中逐条编制、查看出处、补充材料并确认，最后拿到可继续编辑的文件。</p><p>{e(data['decision'])}</p><p class="muted">{e(data['estimate'])} 以下均为计划和验收目标，应用交互与Word导出尚未开始实现。</p></section>
<h2>按验收推进的六个阶段</h2><nav class="timeline">{timeline}</nav><p class="muted">点击阶段可展开任务、产物与验收标准。第3天目标是出处预览，第6天是可操作的单表演示，第12天是跨模板与导出检查，最后完成真实试用和参赛演示整理。</p>{stage_cards}
<h2>前端 后端与Agent怎么分工</h2><section><div class="two"><div><h3>前端三页</h3>{lis(data['architecture']['frontend'])}</div><div><h3>后端工具和数据</h3>{lis(data['architecture']['backend'])}</div></div><p><b>Agent编排：</b>{e(data['architecture']['agent'])}</p><p><b>与Claim的关系：</b>{e(data['architecture']['reuse'])}</p><p><b>模型安排：</b>{e(data['architecture']['model_policy'])}</p></section>
<h2>支撑闭环的最小数据结构</h2><div class="scroll"><table><thead><tr><th>对象</th><th>至少保存什么</th></tr></thead><tbody>{contracts}</tbody></table></div><section class="state"><h3>状态的含义</h3>{lis(data['state_rules'])}<p><b>操作主线：</b>导入 → 解析 → 提取 → 匹配与检查 → 编制草稿 → 用户确认 → 导出；补件或资料变更后回到受影响行的检查与复核。</p></section>
<h2>现有资产与待完成能力</h2><section><div class="two"><div><h3>已经完成</h3>{lis(data['existing']['completed'])}</div><div><h3>还需实现或验证</h3>{lis(data['existing']['not_yet_verified'])}</div></div><p>当前OCR后2B条款题为26/30，合成材料题为1/4；121条全文候选中59条短摘能在至少一个声明页定位。因此，来源绑定、条件与状态定义、结构校验、资料变更重核优先于扩展产品功能。现有492条标准记录包含业务条款组和原编号技术条目，不能当作所有原子义务的数量。</p></section>
<h2>下一次开工先完成什么</h2><section>{lis(data['next_session'])}<p>前三条预览跑通后，再扩展河南样本、接上编辑界面和原表导出。真实企业资料与受访人到试用阶段需要，不阻塞合成样本原型。</p></section>
<h2>依据与可更新计划</h2><section><p>{source_links}</p><p><a href="../../research/product/roadmap.v0.1.json">路线图JSON</a>保存阶段、任务、产物、验收和推进条件，后续按实际进度更新。</p></section></main></html>'''
path=OUT/'投标响应表Agent开发路线图.html'
path.write_text(body)
print(json.dumps({'roadmap':str(path),'data':str(DATA),'stages':len(stages),'tasks':sum(len(x['tasks']) for x in stages)},ensure_ascii=False))
