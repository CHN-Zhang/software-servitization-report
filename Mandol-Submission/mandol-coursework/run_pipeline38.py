"""Compare unchanged hierarchical pipelines. Run --check with no network or charges."""
import os,sys,json,types,subprocess,hashlib,getpass,time,tempfile,logging
from pathlib import Path
from dataclasses import asdict
root=Path(__file__).resolve().parent
repo=root.parent/'Mandol'
sys.path.insert(0,str(repo/'src'))
os.environ['HF_HUB_OFFLINE']='1'
import faiss,openai
from mandol.auto_builder import HierarchicalAutoBuilder,HierarchicalBuilderConfig
from mandol.core.memory_unit import MemoryUnit
from mandol.auto_builder.atomic_memory import PROMPT as extraction
from mandol.auto_builder.l2_insights import PROMPT as insight
logging.disable(logging.INFO)
base=types.ModuleType('mandol.auto_builder.original_6d7af4f')
sys.modules[base.__name__]=base
src=subprocess.check_output(['git','-C',str(repo),'show','6d7af4f:src/mandol/auto_builder/hierarchical_builder.py'])
exec(compile(src,'6d7af4f','exec'),base.__dict__)
model='qwen3.8-flash'
url='https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1'
cases=[
('订单服务','TTL','秒',['2026-12-01 订单服务生产环境TTL为30分钟','2026-12-01 订单服务生产环境TTL为1800秒','2026-12-20 订单服务生产环境TTL由30分钟调整为600秒，因为内存不足','2026-12-01 订单服务测试环境TTL为30分钟','2026-12-21 计划订单服务生产环境TTL改为5分钟'],[1800,600,1800,300]),
('支付服务','最大连接数','个',['2026-12-01 支付服务生产环境最大连接数为100','2026-12-01 支付服务生产环境最大连接数为100','2026-12-01 支付服务测试环境最大连接数为20','2026-12-18 支付服务生产环境最大连接数由100调整为160，因为高峰排队','2026-12-22 计划支付服务生产环境最大连接数改为200'],[100,160,20,200]),
('搜索服务','超时时间','秒',['2026-12-01，搜索服务在生产环境的超时时间是8秒','2026-12-01，搜索服务在测试环境的超时时间是12秒','2026-12-18 起，搜索服务在生产环境的超时时间从8秒降到3秒','2026-12-20 团队提议把搜索服务生产环境超时时间降至2秒，还没有实施','2026-12-21 测试环境没有变更'],[8,3,12,2]),
('库存服务','重试次数','次',['2026-12-01 库存服务生产环境重试次数为3','2026-12-01 库存服务测试环境重试次数为1','2026-12-19 库存服务生产环境重试次数为5','2026-12-19 库存服务生产环境重试次数为7','2026-12-21 计划库存服务生产环境重试次数改为9'],[3,'冲突',1,9])]
def enc(x):return json.dumps(x,ensure_ascii=False,separators=(',',':'))
def write(f,x):
 t=f.with_suffix('.tmp')
 t.write_text(json.dumps(x,ensure_ascii=False,indent=2),encoding='utf8')
 t.replace(f)
def sha(x):return hashlib.sha256(x.encode()).hexdigest()
class Recorder:
 model_name=model
 def __init__(self,folder,client):
  self.folder=folder
  self.client=client
  self.logs=[]
  self.stage='L1'
 def generate_answer(self,prompt,temperature=0,max_tokens=1000,**kw):
  stage=self.stage
  key=sha(enc([model,prompt,temperature,max_tokens]))
  f=self.folder/(stage+'-'+key+'.json')
  if f.exists():
   item=json.loads(f.read_bytes())
  elif self.client is None:
   item=dict(stage=stage,text='{"facts":[]}' if prompt.startswith(extraction) else '{"insights":[]}' if prompt.startswith(insight) else '[0,0,0,0]' if stage=='QA' else 'fixture',ms=0,tokens=0)
  else:
   print(' ',stage,len(self.logs)+1,flush=True)
   t=time.perf_counter()
   try:
    r=self.client.responses.create(model=model,input=prompt,temperature=temperature,
       max_output_tokens=max_tokens,extra_body={'enable_thinking':False})
   except openai.APIError as e:
    raise SystemExit(f'{type(e).__name__} HTTP {getattr(e,"status_code",None)} code={getattr(e,"code",None)}. Rerun to resume.') from None
   if r.status!='completed' or not r.output_text or not r.usage:raise SystemExit('Incomplete response: '+stage)
   item=dict(stage=stage,text=r.output_text,ms=1000*(time.perf_counter()-t),tokens=r.usage.total_tokens,
             usage=r.usage.model_dump(),model=r.model,prompt=prompt)
   write(f,item)
  self.logs.append(item)
  return item['text']

def trial(i,mode,folder,client):
 subject,attr,unit,texts,gold=cases[i]
 rec=Recorder(folder,client)
 with tempfile.TemporaryDirectory() as tmp:
  db=Path(tmp)/'fresh.db'
  opts=dict(l1_temperature=0,l2_temperature=0,llm_max_retries=1)
  if mode=='original':
   b=base.HierarchicalAutoBuilder(llm_client=rec,config=base.HierarchicalBuilderConfig(**opts))
  else:
   cfg=HierarchicalBuilderConfig(**opts,fact_db=str(db),merge_scope_id='bench',fact_mode=mode,
          fact_as_of='2026-12-25',fact_l2_insights=True)
   b=HierarchicalAutoBuilder(llm_client=rec,config=cfg)
  before=[]
  def hook(fn,stage):
   def wrap(*args,**kwargs):
    records=args[0] if args else kwargs["l1_results"]
    rec.stage=stage
    if not before:before.extend(records)
    return fn(*args,**kwargs)
   return wrap
  if mode!='original':b.merge_l1_result=hook(b.merge_l1_result,'merge')
  b.aggregate_l2_from_l1=hook(b.aggregate_l2_from_l1,'L2')
  units=[MemoryUnit(uid=f'u{i}-{j}',raw_data={'text_content':s}) for j,s in enumerate(texts)]
  result=b.run_full_pipeline(units,session_id=f's{i}',session_date='2026-12-25',add_to_system=False)
  if not result['success']:raise SystemExit(str(result['errors']))
  l1=result['l1_results'];l2=result['l2_result']
  if not l2: raise SystemExit('No L2 output: '+mode)
  contents=[u.content for u in l1]+[l2.content]
  records=[asdict(u) for u in l1+[l2]]
  for row in records:row.pop('_sources',None)
  sqlite=db.stat().st_size if db.exists() else 0
 rec.stage='QA'
 q=f"""仅根据下方记忆回答{subject}的{attr}，统一换算成{unit}。只返回含四项的JSON数组，依次为2026-12-10生产值、2026-12-25生产值、2026-12-25测试值、提议或计划但尚未实施的生产值。每项仅填整数。没有证据填"未知"。若同日有互相矛盾且未裁决的生效值填"冲突"。计划不能覆盖当前配置。
记忆如下："""+enc(contents)
 answer=rec.generate_answer(q,max_tokens=256)
 try:pred=json.loads(answer.strip().removeprefix('```json').removesuffix('```').strip())
 except ValueError:pred=None
 matches=[type(x)==type(y) and x==y for x,y in zip(pred,gold)] if isinstance(pred,list) and len(pred)==4 else [False]*4
 build=[r for r in rec.logs if r['stage']!='QA']
 metrics=dict(correct=sum(matches),questions=4,build_calls=len(build),build_tokens=sum(r['tokens'] for r in build),
  build_request_ms=sum(r['ms'] for r in build),qa_tokens=rec.logs[-1]['tokens'],qa_ms=rec.logs[-1]['ms'],
  before=len(before),after=len(l1),L1_bytes=sum(len(u.content.encode()) for u in l1),L2_bytes=len(l2.content.encode()),
  record_bytes=len(enc(records).encode()),sqlite_bytes=sqlite)
 return dict(metrics=metrics,inputs=texts,records=records,merge=result.get('merge_audit'),gold=gold,answer=answer,matches=matches,
             calls=[{k:r[k] for k in ('stage','ms','tokens')} for r in rec.logs])

def main():
 offline='--check' in sys.argv
 with tempfile.TemporaryDirectory() as tmp:
  dest=Path(tmp) if offline else root/'results/qwen38_pipeline'
  dest.mkdir(exist_ok=True)
  client=None
  if not offline:
   print('Up to 52 billable requests. Thinking disabled for all three pipelines.',flush=True)
   key=os.getenv('DASHSCOPE_API_KEY') if '--env' in sys.argv else getpass.getpass('DashScope key: ').strip()
   if not key:raise SystemExit('Missing key')
   client=openai.OpenAI(api_key=key,base_url=url,max_retries=0,timeout=120)
  modes=['original','model','rules']
  totals={m:{} for m in modes}
  for i in range(len(cases)):
   for mode in modes[i%3:]+modes[:i%3]:
    print(i+1,mode,flush=True)
    folder=dest/f'{i+1}-{mode}'
    folder.mkdir(exist_ok=True)
    row=trial(i,mode,folder,client)
    write(folder/'run.json',row)
    for k,v in row['metrics'].items():totals[mode][k]=totals[mode].get(k,0)+v
  write(dest/'summary.json',totals)
  if client:client.close()
  print('Offline check complete' if offline else f'Done: {dest}/summary.json')
if __name__=='__main__': main()

