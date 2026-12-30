"""Run from project root with the Mandol environment. Local cache only."""
import sys,json,csv
from pathlib import Path
from unittest.mock import patch
from contextlib import nullcontext
from dataclasses import replace
root=Path.cwd()
sys.path[:0]=[str(root/'mandol-coursework'),str(root/'Mandol/src')]
import bench_long_v2 as bench
from bench_long_v2 import p,ext,L1ExtractionResult
folder=root/'mandol-coursework/results/final_long/api/7478c04f4f51106d'
rows=json.loads((folder/'stable.json').read_text('utf8'))
original=ext.GradedMergeStrategy.merge_result
def run(inc,dyn,cap):
 bindings={}
 cfg=p.HierarchicalBuilderConfig(dedup_strategy='adaptive_hybrid',merge_scope_id='bench',merge_space_chars=cap,merge_source_bindings=bindings,merge_max_model_calls=200,merge_max_candidate_groups=1000,merge_cache_db=None,merge_api_key='unused',merge_base_url=p.url,merge_model=p.model)
 b=p.HierarchicalAutoBuilder(config=cfg)
 judge=bench.Judge(object(),folder/'responses')
 base=cfg.merge_similarity_threshold
 if base is None:base=ext.LEVELS[cfg.merge_aggressiveness]
 def wrap(self,config,records,custom_prompt=None,*,settled=()):
  if not dyn:config=replace(config,merge_similarity_threshold=base)
  return original(self,config,records,custom_prompt,settled=settled if inc else ())
 fp=fn=count=visits=0
 with patch.object(ext,'_model_client',lambda _:nullcontext(judge)),patch.object(ext.GradedMergeStrategy,'merge_result',wrap):
  for block in rows:
   i=block['block'];batch=[];refs={};pairs=[]
   for w in block['writes']:
    uid=w['uid'];k=w['key'];kind=w['kind'];v=w['variant']
    text=f"批次 B{i:03d} "+w['text']
    if v=='base':refs[k,kind]=uid
    else:pairs.append((refs[k,kind],uid,v not in ('scope','conflict')))
    bindings[uid]=dict(scope_id='bench',subject_id=k,event_id=k+'.'+kind)
    batch.append(L1ExtractionResult('dialog','knowledge',text,uid,[uid],{'session_date':'2026-12-25','extraction_style':'default'}))
   result=b.merge_l1_result(batch);audit=result.audit
   assert not audit['errors'],audit['errors']
   count+=audit['comparisons'];visits+=len(pairs)
   m=dict(audit['uid_map'])
   for x,y,g in pairs:
    merged=m[x]==m[y];fp+=int(merged and not g);fn+=int(not merged and g)
 return [cap,inc,dyn,base,count,judge.calls,fp,fn,visits,sum(len(r.content) for r in result.records)]
with Path(__file__).with_name('ablation.csv').open('w',encoding='utf8',newline='') as f:
 w=csv.writer(f);w.writerow('limit incremental dynamic base comparisons reviews fp fn probes final_chars'.split())
 for cap in [4096,16384]:
  for inc,dyn in [(0,0),(1,0),(0,1),(1,1)]:
   row=run(inc,dyn,cap);print(row,flush=True);w.writerow(row);f.flush()
