from pathlib import Path
import json,importlib.util,statistics,html,hashlib,datetime

ROOT=Path(__file__).resolve().parents[1];DATA=ROOT/'data'
spec=importlib.util.spec_from_file_location('runner',ROOT/'scripts/run_benchmark.py');mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
bench=json.loads((DATA/'benchmark.v0.1.json').read_text());cases={c['id']:c for c in bench['cases']}
configs=[('minicpm5-2b-bf16','MiniCPM5-2B BF16（PDF文本）'),('minicpm-v4.7-1b-q4','MiniCPM-V 4.7 1B Q4_K_M'),('minicpm-ocr-f16-plus-minicpm5-2b','MiniCPM-OCR F16 → MiniCPM5-2B')]
summary={'runs':[],'rows':[],'scope':bench['scope'],'dataset_manifest':json.loads((DATA/'frozen_manifest.json').read_text())}
manual={
 'HN-E01':'漏列价格优惠20%及其材料；未保留▲/普通参数扣分数值，多个要求仅概括。',
 'HN-E02':'漏培训评分项；把业绩所需合同、验收和发票错误挂到著作权要求。引文存在不等于支持关系正确。',
 'HN-E03':'保留禁止照抄及承诺风险；“偏差表已列偏差以外”的范围表达仍不完整。',
 'SX-E01':'识别4个主要资格组；把跨页末行“信用承诺书已上”单列为不完整要求，需跨页续接。',
 'SX-E02':'提取质保、合同发票、好评和售后子项；原始输出尾部多一个右大括号，接口需校验。',
 'SX-E03':'漏正偏离需要证明等要求；单页未提供第39页，不能据此评价跨页冲突识别。',
}
manual_v={
 'HN-E01':'漏20%价格扣除条件及▲/普通参数扣分；将明显低价与报价公式混在一起，把价格优惠材料错误挂到低价公式。',
 'HN-E02':'覆盖5个评分组，但把软件类别和方案内容当作提交材料；漏发票查询记录、名称一致等证据条件。',
 'HN-E03':'引文保留照抄可致无效投标，但后果字段只罗列表头；未完整抽取偏差以外承诺范围。',
 'SX-E01':'漏专业能力等资格组；引文存在改写和页序错配，PDF页序与印刷页码混用。',
 'SX-E02':'主要抽取方案描述，漏质保、业绩合同发票及好评等核心要求；用“不满足后果”占位，没有提取真实后果。',
 'SX-E03':'输出result数组而非result.items，自动计数为0；其中一条记录能读出正偏离证明与负偏离后果，但把印刷95当PDF95，正确PDF页序是97。',
}
for slug,model in configs:
 p=ROOT/'runs'/slug/'results.jsonl'
 if not p.exists():continue
 rawrows=[json.loads(x) for x in p.read_text().splitlines()];rows=[]
 for raw in rawrows:
  c=cases[raw['case_id']];r=dict(raw)
  if not r.get('error') and not slug.startswith('minicpm-ocr-'):r['scoring']=mod.score(c,r['raw_output'])
  r['scoring_version']='3; strict fields, scalar string coercion diagnostic, strict envelope separately'
  if slug=='minicpm5-2b-bf16' and c['kind']=='requirement_extraction':r['manual_review']=manual[c['id']]
  if slug=='minicpm-v4.7-1b-q4' and c['kind']=='requirement_extraction':r['manual_review']=manual_v[c['id']]
  if slug.startswith('minicpm-ocr-') and c['kind']=='requirement_extraction':
   reviews_path=ROOT/'ocr/extraction_review.json'
   r['manual_review']=json.loads(reviews_path.read_text()).get(c['id'],'待逐题复核') if reviews_path.exists() else '待逐题复核'
  rows.append(r)
 (p.parent/'scored_results.jsonl').write_text(''.join(json.dumps(x,ensure_ascii=False)+'\n' for x in rows))
 by={}
 for kind in sorted(set(r['kind'] for r in rows)):
  rr=[r for r in rows if r['kind']==kind]
  by[kind]=dict(cases=len(rr),exact=sum(r['scoring'].get('exact') is True for r in rr),
    value_exact=sum(r['scoring'].get('value_exact') is True for r in rr),value_correct=sum(r['scoring'].get('value_correct',0) for r in rr),
    field_correct=sum(r['scoring'].get('field_correct',0) for r in rr),field_total=sum(r['scoring'].get('field_total',0) for r in rr),
    single_json_object=sum(bool(r['scoring'].get('single_json_object')) for r in rr),
    identifiable_citations=sum(bool(r['scoring'].get('source_pages_identifiable')) for r in rr),
    integration_pass=sum(bool(r['scoring'].get('integration_pass')) for r in rr),
    valid_quote_count=sum(r['scoring'].get('valid_quote_count',0) for r in rr),quote_count=sum(r['scoring'].get('quote_count',0) for r in rr),
    seconds_total=sum(r['seconds'] for r in rr),seconds_median=statistics.median(r['seconds'] for r in rr),errors=sum(bool(r.get('error')) for r in rr))
 run=dict(slug=slug,model=model,by_kind=by,completed=len(rows));summary['runs'].append(run)
 for r in rows:
  s=r['scoring'];errs=s.get('errors',[])
  err='；'.join((f'{x["field"]}: 应为{json.dumps(x["expected"],ensure_ascii=False)}，实际{json.dumps(x["actual"],ensure_ascii=False)}' if isinstance(x,dict) else str(x)) for x in errs)
  if r.get('manual_review'):err=r['manual_review']
  citation=('页码可识别' if s.get('source_pages_identifiable') else '缺少或页码不可识别')+'；'+('单一JSON' if s.get('single_json_object') else 'JSON结构需修复')
  if r['kind']=='vision_qa' and not slug.startswith('minicpm-ocr-'):citation='未给PDF页序映射，不计引用接口；'+('单一JSON' if s.get('single_json_object') else 'JSON结构需修复')
  summary['rows'].append(dict(model=model,run=slug,case_id=r['case_id'],kind=r['kind'],exact=s.get('exact'),field_correct=s.get('field_correct'),field_total=s.get('field_total'),
    seconds=r['seconds'],citation_status=citation,error_summary=err,raw_output=r['raw_output'],question=cases[r['case_id']]['question'],expected=cases[r['case_id']]['expected'],
    source_id=r['source_id'],pdf_pages=cases[r['case_id']]['pdf_pages'],scoring=s))
(DATA/'evaluation_summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2)+'\n')
(DATA/'evaluation_method.json').write_text(json.dumps(dict(
 version=3,task_accuracy='每道定点结构化题的全部指定字段值与类型均正确才算字段全对；不与接口结构通过混合。',
 value_accuracy='另报字符串布尔值true/false及数值字符串转换后的值通过题数；只转换明确标量，不补字段、不修枚举、不改材料列表，不等同完整业务语义准确率。',
 parsing='字段检查允许首个JSON对象直接放字段；单一JSON、result包装和页码类型另行检查，不把解析容错算作接口通过。',
 quote_check='去空白后原文短摘存在性，不证明关联正确、材料齐全或业务结论正确。',
 source_pages='数字字符串可记为页码可识别，但不满足严格数值数组接口；印刷页码与PDF页序不互换。',
 ocr_chain='新增链路先对两份PDF全部181页运行专用OCR，再把识别区域转为文本提供给同一MiniCPM5-2B。开放抽取的引文存在性对OCR上下文评分；原PDF短摘覆盖另见OCR补测报告。4道原图题在OCR链路中改为识别后文本回答，模型与流程不同，不作孤立OCR模型因果比较。',
 vision='上一轮4道原页题不提供OCR文本；未另给印刷页与PDF页序映射，故不以视觉题的source_pages作接口通过结论。图像尺寸与文件哈希保存，默认GGUF视觉预处理，不做裁剪或提示重试。',
 extraction='6道开放抽取题只记录条目与引文存在性并附助手逐题复核观察，不报告完整召回率或专业合规准确率。',
 revision='初次评分器将Python bool误判为数值类型，已仅对原始输出重算；未为此重复模型推理或更改标准答案。',
 runtime_revision='MiniCPM-V先在已有llama.cpp b8500做文本初跑；发现视觉投影器不受支持后，在项目目录使用官方b12123重新运行同一批固定题目，正式表只计新版。旧输出及一次启动尚未就绪的HTTP503记录均另目录保存，不计模型能力得分。',
 probes='开发题HN-E01和SX-Q01包含在总数；其余题固定提示一次运行，无模型训练。',
 limitations=['仅两份历史原件','未获得独立专家复核','相关页预先给定，不测试全文件检索召回','企业资料为合成片段','不涵盖完整标书改写、排版生成或平台提交']),ensure_ascii=False,indent=2)+'\n')
print(json.dumps(summary['runs'],ensure_ascii=False,indent=2))
text_stats={r['slug']:r['by_kind'].get('text_qa',{}) for r in summary['runs']}
v_stats=text_stats.get('minicpm-v4.7-1b-q4',{})

OUT=ROOT.parent/'outputs/01a1aa44-9102-79b0-9f1a-f4a2b2d978cb';OUT.mkdir(parents=True,exist_ok=True)
esc=lambda s:html.escape(str(s))
kind_names={'text_qa':'条款与字段理解','evidence_decision':'合成材料条件判断','requirement_extraction':'开放要求抽取','vision_qa':'原页图像读取'}
trs=''
for run in summary['runs']:
 for kind,v in run['by_kind'].items():
  result=f'{v["exact"]}/{v["cases"]}' if kind!='requirement_extraction' else '另行逐题复核'
  strict=f'{v["integration_pass"]}/{v["cases"]}' if kind not in ('requirement_extraction','vision_qa') else '不计'
  value_result=f'{v["value_exact"]}/{v["cases"]}' if kind!='requirement_extraction' else '另行逐题复核'
  trs+=f'<tr><td>{esc(run["model"])}</td><td>{kind_names[kind]}</td><td>{v["cases"]}</td><td>{result}</td><td>{value_result}</td><td>{strict}</td><td>{v["seconds_median"]:.1f}</td></tr>'
details=''
for r in summary['rows']:
 cls='neutral' if r['exact'] is None else ('ok' if r['exact'] else 'bad')
 loc='、'.join(str(x) for x in r['pdf_pages'])
 details+=f'''<details class="{cls}"><summary>{esc(r['model'])} · {esc(r['case_id'])} · {esc(kind_names[r['kind']])} · {'待人工复核' if r['exact'] is None else ('字段全对' if r['exact'] else '字段有差异')}</summary>
 <p>{esc(r['question'])}</p><p>来源：<a href="../../research/sources/{r['source_id']}.pdf#page={r['pdf_pages'][0]}">PDF第{loc}页</a></p>
 <p>{esc(r['citation_status'])}</p><p>{esc(r['error_summary'])}</p>
 <div class="two"><div><h3>标准字段</h3><pre>{esc(json.dumps(r['expected'],ensure_ascii=False,indent=2))}</pre></div><div><h3>模型原始输出</h3><pre>{esc(r['raw_output'])}</pre></div></div></details>'''
document=f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>投标标准样本与MiniCPM实测</title>
<style>body{{font:16px/1.7 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;color:#172b4d;background:#f5f7fb;margin:0}}main{{max-width:1160px;margin:auto;padding:42px 24px 80px}}h1{{font-size:30px;line-height:1.4}}h2{{font-size:22px;margin-top:38px}}h3{{font-size:16px}}section{{background:white;padding:22px 26px;border:1px solid #dce3ed;border-radius:10px;margin:18px 0}}table{{border-collapse:collapse;width:100%;font-size:14px}}th,td{{text-align:left;padding:11px;border-bottom:1px solid #dce3ed;vertical-align:top}}th{{background:#263b60;color:white}}.scroll{{overflow-x:auto}}.muted{{color:#52647a}}a{{color:#245ab4}}details{{background:white;border:1px solid #dce3ed;border-left:4px solid #b7c2d3;border-radius:7px;margin:10px 0;padding:13px 18px}}details.bad{{border-left-color:#c65c4e}}summary{{cursor:pointer;font-weight:600}}pre{{white-space:pre-wrap;overflow-wrap:anywhere;font:13px/1.65 ui-monospace,monospace;background:#f3f5f9;padding:14px}}.two{{display:grid;grid-template-columns:1fr 1fr;gap:18px}}@media(max-width:750px){{.two{{grid-template-columns:1fr}}main{{padding:20px 12px}}section{{padding:16px}}}}li{{margin:6px 0}}</style>
<main><p class="muted">2026年11月5日 · 两份公开历史采购文件 · 本地推理</p><h1>投标标准样本与 MiniCPM 实测</h1><p><a href="MiniCPM-OCR补测对比报告.html">新增：专用OCR完整181页处理与对比报告</a>。原MiniCPM5文本输入、V4.7直接看图，以及OCR→MiniCPM三条链路分别列示。</p>
<p>这轮测试回答：模型在给定相关页后，能否正确理解条款、保留材料条件、抽取要求并读取原页。它不等同全标书端到端准确率。</p>
<section><h2>标准样本</h2><p>117条逐条整理的业务条款组、375条原编号技术条目、144条材料准备记录、5份原始表结构和8项需保留的问题。企业实际参数、证明材料和偏离状态留空。</p>
<p>样本与逐题观察由当前助手依据原文整理并对照来源，未经独立招投标专家复核。技术清单保留复合条款，未把记录总数当作全部原子义务数。</p>
<p><a href="投标标准样本与模型评测.xlsx">打开工作簿</a> · <a href="../../research/data/standard_samples.v0.1.json">标准样本JSON</a> · <a href="../../research/data/benchmark.v0.1.json">44题测试集与标准字段</a></p></section>
<h2>实际运行结果</h2><div class="scroll"><table><thead><tr><th>模型</th><th>任务</th><th>题数</th><th>字段值和类型全对</th><th>转换布尔/数值字符串后全对</th><th>字段和严格接口同时通过</th><th>单题中位耗时/秒</th></tr></thead><tbody>{trs}</tbody></table></div>
<p class="muted">一次固定提示运行。字段正确要求值和类型一致；另列只转换布尔/数值字符串后的结果，不补缺失字段。JSON包装、页码类型及引用有效性分别计算；要求抽取不换算为“准确率”。BF16与Q4量化、模型规模和后端不同，耗时仅记录本次环境。</p>
<section><h2>怎样理解结果</h2><ul><li>30道文本题检查全部指定字段，4道材料题使用明确标注的合成资料。</li><li>6道开放抽取题记录原文短摘是否存在，并由当前助手逐题检查漏项、条件与证据挂接。引文匹配不代表业务判断正确。</li><li>上一轮V4.7的4道视觉题只给原页图像，不给OCR文本；新增OCR链先识别原页，再交给MiniCPM5-2B读文本回答。上一轮没有另给PDF页序映射，因此不计该组source_pages接口指标。</li><li>数据集在正式推理前冻结；开发/冒烟题为HN-E01和SX-Q01。没有微调或为测试结果修改标准答案。</li><li>未测试长篇标书生成、真实企业证明核验、完整文档检索或交易平台提交。</li></ul><p>MiniCPM-V正式运行器为官方llama.cpp b12123；旧b8500文本初跑与启动未就绪记录另存，不混入正式得分。模型提示及标准字段未改。</p><p><a href="../../research/data/evaluation_method.json">评分方法与边界</a> · <a href="../../research/data/runtime_provenance.json">硬件与权重文件指纹</a> · <a href="https://huggingface.co/openbmb/MiniCPM-V-4.7-1B-gguf/blob/345adbfa02c4a4671e61b7c75502dc9bf24fa93d/README.md">官方GGUF模型卡</a></p></section>
<section><h2>对投标 Agent 的直接影响</h2><p>原PDF文本层输入时，MiniCPM5-2B 在30道文本题中27道全部字段正确，但4道合成材料题只通过1道。MiniCPM-V 4.7 1B Q4的文本题为{v_stats.get("exact",0)}/30，转换明确的布尔及数值字符串后为{v_stats.get("value_exact",0)}/30。不能把结果外推到其他规模、量化或MiniCPM全系列。</p><ul><li>必须保留条款、材料、来源页和后果之间的关联。仅抽出原文短摘，仍可能把业绩发票挂到著作权，或漏掉材料完整性条件。</li><li>适合先做“原页读取 → 要求草稿 → 人工修订矩阵 → 企业材料挂接 → 响应表初稿”。当前结果不足以让模型独立确认材料齐全或自动判定完全响应。</li><li>金额、期限、评分分档与公式由规则核对；企业名称、型号及文件有效期做明确匹配。模型负责提出候选与解释，缺失、冲突和不确定分别显示。</li><li>1B Q4整页图像题为0/4字段及类型全对：每项扣2/0.5分被读成30分，著作权与业绩最高6分被读成2分；印刷95页能读出，但输出带文字，其他布尔字段返回了类型名boolean。不能把0/4解释成完全无法看图，也不能直接承担本场景可靠整页读取。这是上一轮直接看图的结果，不能代表专用MiniCPM-OCR能力；新增专用OCR链结果单独列示，细节见补测报告。</li><li>最小产品用一个持久化任务状态机串接解析、抽取、核对、待确认和导出即可。先把这几步做稳，再决定是否引入复杂多Agent编排。</li></ul></section><h2>逐题记录</h2>{details}</main></html>'''
(OUT/'MiniCPM实测报告.html').write_text(document)
