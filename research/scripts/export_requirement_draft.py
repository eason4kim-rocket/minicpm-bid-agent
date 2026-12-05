"""Publish model drafts without treating source matches as compliance approval."""
from pathlib import Path
import json,html,re,unicodedata
from bs4 import BeautifulSoup

ROOT=Path(__file__).resolve().parents[1];RUN=ROOT/'ocr/runs/both-tenders-f16-v1/results_json'
OUT=ROOT.parent/'outputs/01a1aa44-9102-79b0-9f1a-f4a2b2d978cb'
norm=lambda x:re.sub(r'\s+','',unicodedata.normalize('NFKC',str(x)))
esc=lambda x:html.escape(str(x))

def main():
    files=sorted((ROOT/'ocr/requirements_draft').glob('*.json'));assert len(files)==11
    page_text={};covered=set();rows=[];materials=[];chunk_audit=[]
    for f in files:
        d=json.loads(f.read_text());sid=d['source_id'];ns=list(range(d['first_pdf_page'],d['last_pdf_page']+1))
        covered.update((sid,n) for n in ns)
        for n in ns:
            p=RUN/f'{sid}_page_{n:03}.json';page=json.loads(p.read_text())
            page_text[(sid,n)]=norm(' '.join(BeautifulSoup(b['content'],'html.parser').get_text(' ',strip=True) if '<table' in b['content'] else b['content'] for b in page['crop_blocks']))
        obj=d.get('parsed') or {};items=obj.get('items',[]) if isinstance(obj,dict) else []
        if not isinstance(items,list):items=[]
        chunk_audit.append({'file':f.name,'source_id':sid,'first_page':ns[0],'last_page':ns[-1],'parsed_items':len(items),
          'hit_token_limit':d['hit_token_limit'],'error':d['error'],'exceeds_requested_items':len(items)>10,
          'more_requirements_possible':obj.get('more_requirements_possible') if isinstance(obj,dict) else None})
        for item in items:
            if not isinstance(item,dict):continue
            quote=item.get('quote','');model_pages=item.get('pdf_pages',[])
            candidates=[n for n in ns if norm(quote) and norm(quote) in page_text[(sid,n)]]
            valid_pages=isinstance(model_pages,list) and bool(model_pages) and all(isinstance(n,int) and not isinstance(n,bool) and n in ns for n in model_pages)
            quote_on_model_pages=valid_pages and bool(candidates) and any(n in candidates for n in model_pages)
            warnings=[]
            for key in ['category','requirement','condition','consequence','quote']:
                if not isinstance(item.get(key),str):warnings.append(key+'缺少或类型错误')
            if not isinstance(item.get('materials'),list):warnings.append('materials缺少或不是数组')
            if not valid_pages:warnings.append('pdf_pages缺少、类型错误或超出输入范围')
            if len(str(quote))>60:warnings.append('quote超出提示60字限制')
            rid=f'AUTO-{len(rows)+1:03}'
            r={**item,'id':rid,'source_id':sid,'model_pdf_pages':model_pages,'quote_candidate_pdf_pages':candidates,
               'quote_found_on_model_page':bool(quote_on_model_pages),'schema_warnings':warnings,
               'review_status':'待复核模型草稿','supplier_response':'','supplier_evidence':'','compliance_status':'尚未核验'}
            rows.append(r)
            mats=item.get('materials',[])
            if isinstance(mats,list):
                for material in mats:
                    if not str(material).strip():continue
                    materials.append({'id':f'MAT-AUTO-{len(materials)+1:03}','name':material,'requirement_id':rid,'source_id':sid,
                      'condition':item.get('condition',''),'model_pdf_pages':model_pages,'quote_candidate_pdf_pages':candidates,
                      'supplier_file':'','status':'未提供真实企业材料，尚未核验'})
    assert len(covered)==181
    data={'scope':'All181 pages supplied in 18-page chunks. Prompt requests at most10 priority key-business requirements per chunk; all actual items are retained and excesses flagged. Detailed product parameters retained by source reference. Not exhaustive obligation extraction.',
          'review_status':'Unreviewed MiniCPM5-2B model draft; independent from frozen source-grounded standard','chunks':chunk_audit,'requirements':rows,'materials':materials}
    (ROOT/'ocr/automatic_requirements_and_materials.json').write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n')
    trs=''
    for r in rows:
        sid=r['source_id'];pages=r['model_pdf_pages'];matched=r['quote_candidate_pdf_pages'];page=matched[0] if matched else (pages[0] if isinstance(pages,list) and pages and isinstance(pages[0],int) else None)
        fragment=f'#page={page}' if page is not None else ''
        source=f'<a href="../../research/sources/{sid}.pdf{fragment}">{esc(sid)} · 模型页{esc(pages)} · 短摘定位页{esc(matched)}</a>'
        check=('至少一个声明页命中短摘' if r['quote_found_on_model_page'] else '需回看原页')+'；'+'；'.join(r['schema_warnings'])
        cells=[esc(r['id']),esc(r.get('category','')),esc(r.get('requirement','')),esc(r.get('condition','')),esc(r.get('materials',[])),esc(r.get('consequence','')),source,esc(r.get('quote','')),esc(check)]
        trs+='<tr>'+''.join('<td>'+c+'</td>' for c in cells)+'</tr>'
    mat_trs=''.join('<tr>'+''.join('<td>'+esc(m[k])+'</td>' for k in ['id','name','requirement_id','condition','model_pdf_pages','status'])+'</tr>' for m in materials)
    header='<tr>'+''.join('<th>'+s+'</th>' for s in ['编号','类别','要求草稿','适用条件','材料草稿','后果/评分','来源定位','模型短摘','引用检查'])+'</tr>'
    doc=f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>MiniCPM要求与材料自动草稿</title><style>body{{font:15px/1.7 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;margin:0;color:#172b4d;background:#f5f7fb}}main{{padding:28px;max-width:1800px;margin:auto}}h1{{font-size:28px}}h2{{font-size:21px}}.scroll{{overflow:auto;background:white}}table{{border-collapse:collapse;width:100%;font-size:13px;min-width:1450px}}th,td{{padding:10px;border:1px solid #dce3ed;vertical-align:top;min-width:80px;overflow-wrap:anywhere}}th{{background:#263b60;color:white}}a{{color:#245ab4}}section{{background:white;border:1px solid #dce3ed;padding:18px;margin:20px 0}}@media(max-width:600px){{main{{padding:12px}}}}</style><main><h1>MiniCPM 自动抽取的要求与材料草稿</h1><section><p>所有181页OCR内容均已输入MiniCPM5-2B，按18页分段，提示要求每段优先最多10条关键业务要求；实际超限输出完整保留并在分段审计中标记。当前得到 {len(rows)} 条要求候选及 {len(materials)} 条关联材料记录。技术细项保留清单引用，没有逐条自动拆完所有产品参数；这份草稿不能当作完整义务清单。</p><p>所有行均待复核，与冻结标准样本分开保存。其中 {sum(r["quote_found_on_model_page"] for r in rows)} 条短摘在至少一个声明页命中，{sum(bool(r["schema_warnings"]) for r in rows)} 条有结构、页码范围或长度问题。短摘命中只能证明这些文字在相应页出现，不能证明材料挂接、条件或业务判断正确。没有真实企业资料，因此企业响应、证明文件和满足状态均未填写。</p><p><a href="../../research/ocr/automatic_requirements_and_materials.json">完整JSON与分段审计</a> · <a href="MiniCPM-OCR补测对比报告.html">返回补测报告</a></p></section><h2>要求候选</h2><div class="scroll"><table><thead>{header}</thead><tbody>{trs}</tbody></table></div><h2>关联材料草稿</h2><div class="scroll"><table><thead><tr><th>编号</th><th>材料</th><th>关联要求</th><th>适用条件</th><th>模型页码</th><th>企业资料状态</th></tr></thead><tbody>{mat_trs}</tbody></table></div></main></html>'''
    (OUT/'MiniCPM自动要求与材料草稿.html').write_text(doc)
    print(json.dumps({'chunks':len(files),'pages':len(covered),'requirements':len(rows),'materials':len(materials),
       'quotes_on_model_pages':sum(r['quote_found_on_model_page'] for r in rows),'token_limited_chunks':sum(x['hit_token_limit'] for x in chunk_audit),'unparseable_chunks':sum(x['parsed_items']==0 for x in chunk_audit)},ensure_ascii=False))

if __name__=='__main__':main()
