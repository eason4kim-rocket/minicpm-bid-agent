"""Use OCR-only page content in the previous fixed tasks; preserve outputs."""
from pathlib import Path
import json,time,re,hashlib,importlib.util,html,platform
from bs4 import BeautifulSoup
import mlx.core as mx
from mlx_lm import load,stream_generate
from mlx_lm.sample_utils import make_sampler

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('baseline',ROOT/'scripts/run_benchmark.py')
base=importlib.util.module_from_spec(spec);spec.loader.exec_module(base)
RUN=ROOT/'ocr/runs/both-tenders-f16-v1'
OUT=ROOT/'runs/minicpm-ocr-f16-plus-minicpm5-2b'
MODEL='/Users/eason/Models/minicpm5-2b-12a3808a956f869c767195e9266b59c4d21d92e2'

def plain(content):
    if '<table' in content.lower() or '<tr' in content.lower():
        soup=BeautifulSoup(content,'html.parser')
        for row in soup.find_all('tr'):
            cells=row.find_all(['td','th'],recursive=False)
            row.replace_with('\n'+' | '.join(c.get_text(' ',strip=True) for c in cells)+'\n')
        return html.unescape(soup.get_text(' ',strip=True))
    return html.unescape(content)

def ocr_page(sid,n):
    p=RUN/'results_json'/f'{sid}_page_{n:03}.json'
    data=json.loads(p.read_text())
    blocks=data['crop_blocks']
    text='\n'.join(f'[{b["label"]} #{b["order"]}] '+plain(b.get('content','')) for b in blocks)
    return f'【PDF第{n}页；以下内容来自专用OCR，不含原PDF文本层】\n'+text,p

def main():
    OUT.mkdir(exist_ok=True)
    manifest=json.loads((ROOT/'data/frozen_manifest.json').read_text())
    for name,h in manifest['files'].items():assert hashlib.sha256((ROOT/'data'/name).read_bytes()).hexdigest()==h
    bench=json.loads((ROOT/'data/benchmark.v0.1.json').read_text());cases=bench['cases']
    results=OUT/'results.jsonl';done={r['case_id'] for r in map(json.loads,results.read_text().splitlines())} if results.exists() else set()
    model,tok=load(MODEL)
    runtime={'backend':'mlx','model':MODEL,'platform':platform.platform(),'input_manifest':manifest,
       'ocr_model':'MiniCPM-OCR-1.0 F16','scope':'Fixed 44 tasks; source context replaced by OCR blocks. Vision tasks now answered from OCR text; no model-independent comparison implied.',
       'temperature':0,'max_qa_tokens':256,'max_extraction_tokens':1800,'native_pdf_text_used':False}
    (OUT/'runtime.json').write_text(json.dumps(runtime,ensure_ascii=False,indent=2))
    for original in cases:
        if original['id'] in done:continue
        c=dict(original);parts=[];inputs={}
        for n in c['pdf_pages']:
            t,p=ocr_page(c['source_id'],n);parts.append(t);inputs[str(p.relative_to(ROOT))]=hashlib.sha256(p.read_bytes()).hexdigest()
        c['context']='\n\n'.join(parts)
        prompt=base.prompt_for(c)
        (OUT/(c['id']+'.prompt.txt')).write_text(prompt)
        t=time.perf_counter();output='';error=None;tokens=0
        try:
            rendered=tok.apply_chat_template([{'role':'user','content':prompt}],tokenize=False,add_generation_prompt=True,enable_thinking=False)
            for res in stream_generate(model,tok,rendered,max_tokens=1800 if c['kind']=='requirement_extraction' else 256,sampler=make_sampler(temp=0)):
                output+=res.text;tokens=res.generation_tokens
                if time.perf_counter()-t>180:raise TimeoutError('per-case 180s limit')
            mx.clear_cache()
        except Exception as e:error=f'{type(e).__name__}: {e}'
        scoring=base.score(c,output) if not error else {'json_valid':False,'exact':False,'errors':[error]}
        if c['kind']=='requirement_extraction':
            native=''.join(json.loads((ROOT/'data'/f'{c["source_id"]}.pages.json').read_text())[n-1]['raw_text'] for n in c['pdf_pages'])
            obj=base.parse_json(output) or {};res=obj.get('result',obj)
            items=res.get('items',[]) if isinstance(res,dict) else []
            scoring['quotes_exactly_present_in_native_pdf']=sum(bool(q:=re.sub(r'\s+','',i.get('quote',''))) and q in re.sub(r'\s+','',native) for i in items)
        row={'case_id':c['id'],'kind':c['kind'],'source_id':c['source_id'],'pdf_pages':c['pdf_pages'],
            'seconds':time.perf_counter()-t,'raw_output':output,'output_tokens':tokens,'error':error,'scoring':scoring,
            'prompt_sha256':hashlib.sha256(prompt.encode()).hexdigest(),'ocr_input_files':inputs}
        with results.open('a') as f:f.write(json.dumps(row,ensure_ascii=False)+'\n')
        print(json.dumps({k:row[k] for k in ['case_id','kind','seconds','error','scoring']},ensure_ascii=False),flush=True)

if __name__=='__main__':main()
