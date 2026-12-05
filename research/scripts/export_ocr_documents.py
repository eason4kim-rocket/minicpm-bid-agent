"""Export complete OCR documents and audit frozen source-anchor coverage."""
from pathlib import Path
import json,html,re,hashlib,unicodedata,collections
from bs4 import BeautifulSoup

ROOT=Path(__file__).resolve().parents[1]
RUN=ROOT/'ocr/runs/both-tenders-f16-v1'
OUT=ROOT.parent/'outputs/01a1aa44-9102-79b0-9f1a-f4a2b2d978cb'
DOC=ROOT/'ocr/documents'

def visible(content):
    if '<table' in content.lower():
        soup=BeautifulSoup(content,'html.parser')
        return soup.get_text(' ',strip=True)
    return html.unescape(content)

def safe_content(content):
    if '<table' not in content.lower():return '<p>'+html.escape(content).replace('\n','<br>')+'</p>'
    soup=BeautifulSoup(content,'html.parser')
    allowed={'table','thead','tbody','tfoot','tr','td','th','caption','br'}
    for tag in list(soup.find_all(True)):
        if tag.name not in allowed:tag.unwrap();continue
        attrs={}
        for a in ['rowspan','colspan']:
            v=str(tag.attrs.get(a,''))
            if v.isdigit() and 0<int(v)<1000:attrs[a]=v
        tag.attrs=attrs
    return str(soup)

def norm(s,fold=False):
    if fold:s=unicodedata.normalize('NFKC',s)
    return re.sub(r'\s+','',s)

def math_norm(s):
    # Diagnostic equivalence only; OCR outputs and downstream input stay untouched.
    for macro,symbol in [(r'\geqslant','≥'),(r'\geq','≥'),(r'\leqslant','≤'),(r'\leq','≤')]:
        s=s.replace(macro,symbol)
    return norm(s.replace('$',''),True)

def main():
    DOC.mkdir(exist_ok=True)
    standard=json.loads((ROOT/'data/standard_samples.v0.1.json').read_text())
    all_pages={};stats=collections.Counter();summaries=[]
    titles={'henan-software':'河南标书','shaanxi-equipment':'陕西标书'}
    for sid,count in [('henan-software',66),('shaanxi-equipment',115)]:
        pages=[];sections=[];hashes={}
        for n in range(1,count+1):
            f=RUN/'results_json'/f'{sid}_page_{n:03}.json'
            if not f.exists():raise RuntimeError(f'OCR incomplete: missing {f.name}')
            d=json.loads(f.read_text());assert d['source']['page_index']==n-1
            blocks=d['crop_blocks'];stats.update(b['status'] for b in blocks)
            page={'pdf_page':n,'source':d['source'],'width':d['image_width'],'height':d['image_height'],
                  'blocks':blocks,'markdown':d['markdown']}
            pages.append(page);all_pages[(sid,n)]='\n'.join(visible(b.get('content','')) for b in blocks)
            hashes[f.name]=hashlib.sha256(f.read_bytes()).hexdigest()
            content=''.join('<div class="region"><span class="label">'+html.escape(b['label'])+' · 区域 '+str(b['order'])+' · '+html.escape(b['status'])+'</span>'+safe_content(b.get('content',''))+'</div>' for b in blocks)
            sections.append(f'<section id="p{n}"><h2>PDF 第 {n} 页 <a href="../../research/sources/{sid}.pdf#page={n}">对照原页</a></h2>{content}</section>')
        document={'model':'MiniCPM-OCR 1.0 F16','layout':'PP-DocLayoutV3','source_id':sid,'physical_pages':count,'pages':pages,'page_result_hashes':hashes}
        (DOC/(sid+'.ocr.json')).write_text(json.dumps(document,ensure_ascii=False,indent=2)+'\n')
        links=' '.join(f'<a href="#p{n}">{n}</a>' for n in range(1,count+1))
        body=''.join(sections)
        page_html=f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{titles[sid]} · MiniCPM-OCR全文</title><style>body{{font:15px/1.7 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;color:#172b4d;background:#f5f7fb}}main{{max-width:1180px;margin:auto;padding:24px}}section{{background:white;border:1px solid #dce3ed;padding:20px;margin:24px 0;overflow:auto}}h1{{font-size:27px}}h2{{font-size:20px}}h2 a{{font-size:14px}}a{{color:#245ab4}}nav a{{display:inline-block;padding:2px 7px}}table{{border-collapse:collapse;width:100%;font-size:13px}}td,th{{border:1px solid #aab8ca;padding:7px;vertical-align:top}}.region{{margin:12px 0}}.label{{font-size:11px;color:#687a90}}p{{margin:3px 0 12px;white-space:normal}}@media(max-width:600px){{main{{padding:8px}}section{{padding:12px}}}}@media print{{section{{break-before:page}}nav,.label{{display:none}}}}</style><main><h1>{titles[sid]} · MiniCPM-OCR 全文</h1><p>全部 {count} 页由页面图像识别；保留区域、页脚及表格。这里展示模型原始识别内容经SDK表格转换后的结果，未经人工修订。页序为源PDF物理页序。</p><nav>{links}</nav>{body}</main></html>'''
        (OUT/(titles[sid]+'-MiniCPM-OCR全文.html')).write_text(page_html)
        summaries.append({'source_id':sid,'pages':count,'blocks':sum(len(p['blocks']) for p in pages),'tables':sum(b['label']=='table' for p in pages for b in p['blocks'])})
    records=[]
    for req in standard['requirements']:
        for ref in req['references']:
            text=all_pages[(req['source_id'],ref['pdf_page'])];anchor=ref['anchor']
            records.append({'requirement_id':req['id'],'source_id':req['source_id'],'pdf_page':ref['pdf_page'],'anchor':anchor,
              'exact_after_whitespace':norm(anchor) in norm(text),'exact_after_nfkc_whitespace':norm(anchor,True) in norm(text,True),
              'equivalent_after_math_notation':math_norm(anchor) in math_norm(text)})
    audit={'sources':summaries,'status_counts':dict(stats),'reference_anchors':len(records),'covered_exact':sum(r['exact_after_whitespace'] for r in records),
           'covered_nfkc':sum(r['exact_after_nfkc_whitespace'] for r in records),
           'covered_math_notation':sum(r['equivalent_after_math_notation'] for r in records),'records':records,
           'metric_limit':'Frozen short-anchor literal presence, not OCR accuracy, CER, complete requirement recall or correctness of table-cell associations.'}
    (ROOT/'ocr/source_coverage.json').write_text(json.dumps(audit,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({k:v for k,v in audit.items() if k!='records'},ensure_ascii=False,indent=2))

if __name__=='__main__':main()
