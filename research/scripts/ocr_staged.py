"""Run the official OCR SDK on both complete PDFs, with resumable stages."""
from pathlib import Path
import argparse,json,logging,hashlib
import torch
from importlib.resources import files
from minicpmvocr import load_config
from minicpmvocr.pipeline import parse_layout_run,prepare_run,infer_run

ROOT=Path(__file__).resolve().parents[1]

def config():
    return load_config(str(files('minicpmvocr').joinpath('configs/minicpmvocr.yaml')),overrides={
      'run':{'run_root':str(ROOT/'ocr/runs'),'run_tag':'both-tenders-f16-v1','mode':'full','seed':42},
      'input':{'files_dir':str(ROOT/'sources'),'file_path':'','limit':0},
      'engine':{'type':'llamacpp','server_url':'http://127.0.0.1:18848','model_name':'minicpm-ocr',
                'max_model_len':8192,'request_timeout_sec':300},
      'layout':{'provider':'ppdoclayout3_torch','model_dir':str(ROOT/'models/ppdoclayout-v3-torch'),
                'device':'cpu','threshold':0.3,'use_ocr_for_image_block':True},
      'upright':{'enabled':False},
      'pipeline':{'queue_mode':'serial','max_workers':2,'page_workers':2,'render_workers':1,
                  'save_crops':True,'save_pages':True,'overlap_layout':False},
      'decode':{'temperature':0.0,'top_p':0.001,'top_k':1},
      'logging':{'level':'INFO','progress_log_every':1},
      'tts':{'enabled':False},
    })

def main():
    p=argparse.ArgumentParser();p.add_argument('stage',choices=['layout','prepare','infer']);a=p.parse_args()
    logging.basicConfig(level=logging.INFO);torch.set_num_threads(4)
    cfg=config();out=ROOT/'ocr';out.mkdir(exist_ok=True)
    (out/'effective_config.json').write_text(json.dumps(cfg,ensure_ascii=False,indent=2))
    if a.stage=='layout':result=parse_layout_run(cfg)
    elif a.stage=='prepare':result=prepare_run(cfg)
    else:
        meta_path=Path(cfg['_meta']['run_dir'])/'run_meta.json'
        if meta_path.exists():
            meta=json.loads(meta_path.read_text())
            meta['pipeline']=cfg['pipeline'];meta['engine']=cfg['engine']
            meta_path.write_text(json.dumps(meta,ensure_ascii=False,indent=2))
        result=infer_run(cfg)
    (out/(a.stage+'_summary.json')).write_text(json.dumps(result,ensure_ascii=False,indent=2))
    print(json.dumps(result,ensure_ascii=False,indent=2),flush=True)

if __name__=='__main__':main()
