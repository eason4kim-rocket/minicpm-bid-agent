from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests, hashlib, json, time, os

ROOT=Path(__file__).resolve().parents[1]/'models/ppdoclayout-v3-torch'
REPO='PaddlePaddle/PP-DocLayoutV3_safetensors'
REV='e4f489dc536556fc1be02b973ba06756e0d4a2ac'
NAMES=['config.json','preprocessor_config.json','model.safetensors']
CHUNK=8*1024*1024
meta=requests.get(f'https://huggingface.co/api/models/{REPO}/tree/{REV}',timeout=25).json()
files={x['path']:x for x in meta if x['path'] in NAMES}
(ROOT/'official_file_metadata.json').write_text(json.dumps(files,indent=2))
tasks=[]
for name in NAMES:
    size=files[name]['size'];dst=ROOT/name
    if dst.exists() and dst.stat().st_size==size:continue
    parts=ROOT/(name+'.parts');parts.mkdir(exist_ok=True)
    prior=ROOT/(name+'.download')
    if prior.exists():
        with prior.open('rb') as f:
            for start in range(0,prior.stat().st_size//CHUNK*CHUNK,CHUNK):
                p=parts/str(start);b=f.read(CHUNK)
                if not p.exists():p.write_bytes(b)
    for start in range(0,size,CHUNK):
        end=min(start+CHUNK,size)-1;p=parts/str(start)
        if not p.exists() or p.stat().st_size!=end-start+1:tasks.append((name,start,end))

def get(task):
    name,start,end=task;dest=ROOT/(name+'.parts')/str(start);last=None
    for attempt in range(3):
        try:
            url=f'https://huggingface.co/{REPO}/resolve/{REV}/{name}?download=true&chunk_start={start}'
            with requests.get(url,headers={'Range':f'bytes={start}-{end}'},stream=True,timeout=(20,50)) as r:
                r.raise_for_status()
                if not ((r.status_code==200 and start==0 and end+1==files[name]['size']) or (r.status_code==206 and r.headers.get('content-range','').startswith(f'bytes {start}-{end}/'))):
                    raise ValueError('Range response mismatch')
                temp=dest.with_suffix('.tmp')
                with temp.open('wb') as f:
                    for b in r.iter_content(1024*1024):f.write(b)
                if temp.stat().st_size!=end-start+1:raise ValueError('Chunk size mismatch')
                temp.rename(dest);return task
        except Exception as e:last=e
    raise RuntimeError(f'{name} range {start}: {type(last).__name__}')

print('range_chunks_needed',len(tasks),flush=True)
with ThreadPoolExecutor(max_workers=24) as pool:
    futs=[pool.submit(get,t) for t in tasks]
    for i,f in enumerate(as_completed(futs),1):
        f.result()
        if i%10==0 or i==len(futs):print('chunks_complete',i,'/',len(futs),flush=True)

records=[]
for name in NAMES:
    dst=ROOT/name;size=files[name]['size']
    if not dst.exists():
        temp=dst.with_suffix('.assembling');h=hashlib.sha256()
        with temp.open('wb') as out:
            for start in range(0,size,CHUNK):
                b=(ROOT/(name+'.parts')/str(start)).read_bytes();out.write(b);h.update(b)
        digest=h.hexdigest();expected=files[name].get('lfs',{}).get('oid')
        if expected and digest!=expected:raise ValueError('Official LFS hash mismatch')
        if temp.stat().st_size!=size:raise ValueError('Assembled size mismatch')
        temp.rename(dst)
    else:digest=hashlib.sha256(dst.read_bytes()).hexdigest()
    records.append(dict(name=name,bytes=size,sha256=digest,official_lfs_oid=files[name].get('lfs',{}).get('oid')))
    print('verified',name,size,digest,flush=True)
(ROOT/'provenance.json').write_text(json.dumps(dict(repo_id=REPO,revision=REV,quantization='FP32',retrieved_date='2026-11-05',files=records),indent=2))
