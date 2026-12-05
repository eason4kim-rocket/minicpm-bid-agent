"""Compare the OCR→MiniCPM chain with untouched previous runs."""
from pathlib import Path
import json,html,collections,statistics

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT.parent/'outputs/01a1aa44-9102-79b0-9f1a-f4a2b2d978cb'
esc=lambda s:html.escape(str(s))

def read_rows(slug):
    return {r['case_id']:r for r in map(json.loads,(ROOT/'runs'/slug/'results.jsonl').read_text().splitlines())}

def main():
    native=read_rows('minicpm5-2b-bf16')
    vision=read_rows('minicpm-v4.7-1b-q4')
    new=read_rows('minicpm-ocr-f16-plus-minicpm5-2b')
    assert len(new)==44,'Downstream fixed probe incomplete'
    bench=json.loads((ROOT/'data/benchmark.v0.1.json').read_text());cases={c['id']:c for c in bench['cases']}
    coverage=json.loads((ROOT/'ocr/source_coverage.json').read_text())
    manual_path=ROOT/'ocr/extraction_review.json'
    manual=json.loads(manual_path.read_text()) if manual_path.exists() else {}
    groups={};details=[];comparisons=[]
    kinds={'text_qa':'条款理解','evidence_decision':'合成材料核对','requirement_extraction':'要求抽取','vision_qa':'原页读取后的字段回答'}
    for kind,title in kinds.items():
        rr=[r for r in new.values() if r['kind']==kind]
        before=vision if kind=='vision_qa' else native
        old=[before[r['case_id']] for r in rr]
        # Previous raw scores contained an early bool-typing bug; use rescored records.
        if kind!='vision_qa':
            old_map={r['case_id']:r for r in map(json.loads,(ROOT/'runs/minicpm5-2b-bf16/scored_results.jsonl').read_text().splitlines())}
            old=[old_map[r['case_id']] for r in rr]
        counts={'cases':len(rr),'before_exact':sum(r['scoring'].get('exact') is True for r in old),
            'after_exact':sum(r['scoring'].get('exact') is True for r in rr),
            'after_value_exact':sum(r['scoring'].get('value_exact') is True for r in rr),
            'after_integration_pass':sum(bool(r['scoring'].get('integration_pass')) for r in rr),
            'after_median_seconds':statistics.median(r['seconds'] for r in rr),
            'improved':[r['case_id'] for r,o in zip(rr,old) if r['scoring'].get('exact') is True and o['scoring'].get('exact') is not True],
            'regressed':[r['case_id'] for r,o in zip(rr,old) if r['scoring'].get('exact') is not True and o['scoring'].get('exact') is True]}
        if kind=='requirement_extraction':
            counts['after_items']=sum(r['scoring'].get('items',0) for r in rr)
            counts['quotes_in_ocr']=sum(r['scoring'].get('valid_quote_count',0) for r in rr)
            counts['quotes_in_native']=sum(r['scoring'].get('quotes_exactly_present_in_native_pdf',0) for r in rr)
        groups[kind]=counts
        for r,o in zip(rr,old):
            c=cases[r['case_id']];status='逐题复核' if kind=='requirement_extraction' else ('字段全对' if r['scoring'].get('exact') is True else '有差异')
            review=manual.get(r['case_id'],'')
            if review:review='<p>'+esc(review)+'</p>'
            notes=esc(json.dumps(r['scoring'].get('errors',[]),ensure_ascii=False))
            comparisons.append({'case_id':r['case_id'],'kind':kind,'before_scoring':o['scoring'],'after_scoring':r['scoring'],'review':manual.get(r['case_id'])})
            detail=f'''<details><summary>{esc(r['case_id'])} · {title} · {status}</summary><p>{esc(c['question'])}</p><p>来源：{esc(c['source_id'])} PDF {esc(c['pdf_pages'])}</p>{review}<p>{notes}</p><div class="three"><div><h3>标准字段</h3><pre>{esc(json.dumps(c['expected'],ensure_ascii=False,indent=2))}</pre></div><div><h3>上一轮输出</h3><pre>{esc(o['raw_output'])}</pre></div><div><h3>OCR → MiniCPM 输出</h3><pre>{esc(r['raw_output'])}</pre></div></div></details>'''
            details.append(detail)
    data={'groups':groups,'ocr_coverage':{k:v for k,v in coverage.items() if k!='records'},'comparisons':comparisons}
    (ROOT/'ocr/comparison.json').write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n')
    table=''
    for kind,v in groups.items():
        bef=f'{v["before_exact"]}/{v["cases"]}';aft=f'{v["after_exact"]}/{v["cases"]}';normalized=f'{v["after_value_exact"]}/{v["cases"]}'
        if kind=='requirement_extraction':bef=aft=normalized='逐题复核，不计准确率'
        note='同一MiniCPM5-2B，输入由PDF文本层换为OCR内容' if kind!='vision_qa' else '上一轮为V4.7 1B Q4直接看图；这轮为OCR F16→MiniCPM5-2B，模型及流程均不同'
        table+=f'<tr><td>{kinds[kind]}</td><td>{bef}</td><td>{aft}</td><td>{normalized}</td><td>{note}</td></tr>'
    changes=''
    for kind in ['text_qa','evidence_decision']:
        v=groups[kind];changes+=f'<p>{kinds[kind]}：改善题 {esc(v["improved"])}；退步题 {esc(v["regressed"])}。</p>'
    draft_path=ROOT/'ocr/automatic_requirements_and_materials.json'
    draft=json.loads(draft_path.read_text()) if draft_path.exists() else {}
    draft_count=len(draft.get('requirements',[]));material_count=len(draft.get('materials',[]))
    draft_excess=sum(c.get('exceeds_requested_items',False) for c in draft.get('chunks',[]))
    draft_located=sum(r.get('quote_found_on_model_page',False) for r in draft.get('requirements',[]))
    draft_flagged=sum(bool(r.get('schema_warnings')) for r in draft.get('requirements',[]))
    fail=sum(v for k,v in coverage['status_counts'].items() if k!='ok')
    timing=json.loads((ROOT/'ocr/timing.json').read_text())
    ocr_minutes=timing['ocr_wall_seconds']/60
    extraction_json_before=sum(r['scoring'].get('single_json_object',False) for r in native.values() if r['kind']=='requirement_extraction')
    extraction_json_after=sum(r['scoring'].get('single_json_object',False) for r in new.values() if r['kind']=='requirement_extraction')
    body=f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>MiniCPM-OCR补测对比</title><style>body{{font:16px/1.7 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;background:#f5f7fb;color:#172b4d;margin:0}}main{{max-width:1240px;margin:auto;padding:32px 24px 72px}}h1{{font-size:30px}}h2{{font-size:22px}}h3{{font-size:16px}}section,details{{background:white;border:1px solid #dce3ed;border-radius:8px;padding:18px 22px;margin:16px 0}}a{{color:#245ab4}}.scroll{{overflow:auto}}table{{border-collapse:collapse;width:100%;font-size:14px}}th,td{{padding:11px;border-bottom:1px solid #dce3ed;text-align:left;vertical-align:top}}th{{background:#263b60;color:white}}.three{{display:grid;grid-template-columns:repeat(3,1fr);gap:14px}}pre{{white-space:pre-wrap;overflow-wrap:anywhere;background:#f3f5f9;padding:12px;font:13px/1.6 ui-monospace,monospace}}summary{{cursor:pointer;font-weight:600}}li{{margin:8px 0}}@media(max-width:800px){{.three{{grid-template-columns:1fr}}main{{padding:18px 12px}}section,details{{padding:14px}}}}</style><main><p>2026年11月5日 · 本地完整PDF识别 · 固定题复测</p><h1>专用 OCR 接入后的投标任务对比</h1>
<section><h2>这轮实际做了什么</h2><p>两份原始PDF全部181页先渲染为图像，交由PP-DocLayoutV3划分区域，再用MiniCPM-OCR 1.0 F16和必需的4×视觉投影器逐块识别，使用官方minicpm-ocr SDK 1.0.4。识别模型没有读取原PDF文本层。随后只把OCR内容交给原来的MiniCPM5-2B BF16，重跑同一批44道任务。</p><p>OCR结果共 {sum(x['blocks'] for x in coverage['sources'])} 个区域，非ok状态 {fail} 个。成功运行不等于识别内容全部正确。本机Apple M4、24GB统一内存，这次OCR阶段约 {ocr_minutes:.1f} 分钟，版面检测另约94秒；不含首次下载与安装时间。</p><p><a href="河南标书-MiniCPM-OCR全文.html">河南66页OCR全文</a> · <a href="陕西标书-MiniCPM-OCR全文.html">陕西115页OCR全文</a> · <a href="../../research/ocr/documents/henan-software.ocr.json">河南结构化JSON</a> · <a href="../../research/ocr/documents/shaanxi-equipment.ocr.json">陕西结构化JSON</a></p></section>
<section><h2>全文关键要求与材料草稿</h2><p>另将所有181页OCR内容分段交给MiniCPM5-2B生成关键要求及关联材料草稿。每18页提示优先抽取10条，实际超限另行标记；技术细项保留清单引用，不能视为全部义务已拆完。它与固定44题评测独立，也不替换原冻结标准样本。当前得到 {draft_count} 条要求候选与 {material_count} 条关联材料记录，{draft_excess} 段超出提示条数；全部为待复核模型草稿。只有 {draft_located} 条短摘能在至少一个模型声明页中精确定位，另有 {draft_flagged} 条出现结构、页码范围或长度问题；原文改写与错误页码均未自动替模型修正。</p><p><a href="MiniCPM自动要求与材料草稿.html">查看自动草稿与来源定位</a> · <a href="../../research/ocr/automatic_requirements_and_materials.json">自动草稿JSON</a></p></section><h2>与上一轮的固定题对比</h2><div class="scroll"><table><thead><tr><th>任务</th><th>上一轮字段值与类型全对</th><th>专用OCR后全对</th><th>转换明确标量字符串后全对</th><th>比较口径</th></tr></thead><tbody>{table}</tbody></table></div><p>每题全部指定字段值与类型一致才通过；辅助列只转换明确的数字和true/false字符串，不补字段、不修材料列表。视觉组比较的是两条不同处理链，不能单独归因于OCR模型。文本组也包含版面重构和文本呈现格式的变化。</p>
<section><h2>应怎样使用这些结果</h2><p>原页读取后的4题从0/4变为3/4；同一MiniCPM5-2B的文本题从27/30变为26/30，材料题仍为1/4。OCR已经保留六年质保得3分、发票查验等条件，但后续模型仍误读或漏用。新增错误是将基础质保3年答成4年，且否认加分要求原厂质保。印刷95页被后续模型误答为PDF页序97；原OCR页脚实际正确。</p>{changes}<p>开放抽取的业务关联有局部改善，例如河南业绩材料不再挂到著作权；但单一有效JSON由 {extraction_json_before}/6 变为 {extraction_json_after}/6。字段值、关联逻辑和接口结构必须分别校验。</p><p>材料核对沿用4个明确标注的合成企业案例，没有真实企业资质文件。本评测将“已有材料但主体/型号不符”记为conflict，模型两题都记成missing_material；这是分类标签差异，不能等同两次误判通过。另一题实质上漏掉了发票查验打印件。结果不代表真实投标核验已通过。要求抽取沿用6段固定片段，逐题检查条件、证明材料和后果挂接，不把原文引用存在换算成业务准确率。</p><p>原标准样本的 {coverage['reference_anchors']} 条来源短摘中，去空白后在OCR同页完整出现 {coverage['covered_exact']} 条；再做NFKC字符规范化后为 {coverage['covered_nfkc']} 条。将≥/≤的LaTeX等价写法另作诊断归一后，覆盖为 {coverage["covered_math_notation"]} 条。14条差异只是数学符号表达方式；仍有3条不匹配，其中发现≥12lm/w被识别为≥121m/w、一处连接词遗漏、一处标点变化。这些都是固定短摘的覆盖检查，不是完整OCR准确率、CER或要求召回率，不能外推为全文只存在3处错误。原始OCR及正式模型输入均未为此修正。</p><p>本轮未部署Jev。Jev检查OCR文本与图像的一致性，不能替代材料真实性或招标条款满足性的判断。<a href="../../research/ocr/recognition_observations.json">OCR差异复核记录</a>保留了单位等问题。</p></section>
<section><h2>复现资料与边界</h2><p><a href="../../research/ocr/test_plan.json">测试计划</a> · <a href="../../research/ocr/runtime_provenance.json">模型修订、文件指纹与运行器</a> · <a href="../../research/ocr/comparison.json">逐题对比JSON</a> · <a href="../../research/ocr/source_coverage.json">来源短摘核对明细</a> · <a href="MiniCPM实测报告.html">上一轮报告</a></p><p>原标准样本及44题标准字段保持原冻结版本，原始推理记录不覆盖。仍是两份历史文件，尚未经独立招投标专家复核；定点页任务不测试全标书检索召回、完整标书生成或平台提交。</p></section><h2>逐题查看</h2>{''.join(details)}</main></html>'''
    (OUT/'MiniCPM-OCR补测对比报告.html').write_text(body)
    print(json.dumps(groups,ensure_ascii=False,indent=2))

if __name__=='__main__':main()
