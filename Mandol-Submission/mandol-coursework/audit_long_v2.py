"""Audit a completed v2 run, without loading models or using the network."""
import json,csv,sys
from collections import defaultdict
from pathlib import Path
root=Path(sys.argv[1])
read=lambda f:json.loads(f.read_bytes())
cfg=read(root/'config.json')
runs=list(csv.DictReader((root/'scores.csv').open(encoding='utf-8-sig')))
modes=cfg.get('modes',['recent','original_bm25','hybrid','adaptive','lru','lfu'])
assert len(runs)==len(cfg['limits'])*len(cfg['profiles'])*len(modes)
assert len({(r['mode'],r['profile'],r['limit']) for r in runs})==len(runs)
def pct(values):
    xs=[x for x in values if x is not None]
    return round(100*sum(xs)/len(xs),2) if xs else ''
reference=None
groups=defaultdict(list)
for profile in cfg['profiles']:
    rows=read(root/(profile+'.json'))
    assert len(rows)==cfg['blocks']
    writes=[b['writes'] for b in rows]
    if reference is not None:assert reference==writes
    reference=writes
    seen=set()
    for block in rows:
        for w in block['writes']:
            seen.add(w['key']+'.'+(w['variant'] if w['variant'] in ('scope','conflict') else w['kind']))
        for q in block['questions']:assert set(q['refs'])<=seen
    expected=[q for b in rows for q in b['questions']]
    for r in runs:
        if r['profile']!=profile:continue
        mode=r['mode'];limit=r['limit']
        details=read(root/profile/limit/mode/'details.json')
        assert len(details['reads'])==len(expected)==int(r['queries'])
        assert len(details['pairs'])==5*len(rows)
        assert len(details['reviews'])==int(r['reviews'])
        if mode in ('lru','lfu','rebuild'):assert int(r['peak'])<=int(limit)
        if 'rebuilds' in r:
            assert len(details['rebuild_events'])==int(r['rebuilds'])
            assert all(e['after']<=int(limit) for e in details['rebuild_events'])
        for x,q in zip(details['reads'],expected):
            assert all(x[k]==v for k,v in q.items())
            assert len(x['ids'])<=cfg['top']
            assert len(json.dumps(x['evidence'],ensure_ascii=False,separators=(',',':')))<=cfg['budget']
            assert all(int(u.split('-')[0][1:])<=x['block'] for u in x['ids'])
            assert (x['correct'] is not None)==(cfg['api'] and (x['block']%cfg['stride']==(x['block']//cfg['stride'])%min(2,cfg['stride']) or x['block']==len(rows)-1))
            groups[profile,limit,mode,q['kind']].append(x)
        assert str(pct(x['ref_coverage'] for x in details['reads']))==r['ref_pct']
        assert str(pct(x['correct'] for x in details['reads']))==r['qa_pct']
with (root/'by_task.csv').open('w',encoding='utf-8-sig',newline='') as f:
    w=csv.writer(f)
    w.writerow('profile limit mode task n resident_pct ref_pct n_qa qa_pct'.split())
    for k,xs in groups.items():
        w.writerow([*k,len(xs),pct(x['resident'] for x in xs),pct(x['ref_coverage'] for x in xs),
                    sum(x['correct'] is not None for x in xs),pct(x['correct'] for x in xs)])
print('Validated',len(runs),'runs,',sum(int(r['queries']) for r in runs),'reads')
for mode in modes:
    a=[x for k,g in groups.items() if k[2]==mode for x in g]
    print(mode,pct(x['resident'] for x in a),pct(x['ref_coverage'] for x in a),pct(x['correct'] for x in a))

# Additive reports also work for saved API runs made before entity retrieval.
from long_metrics import metrics,normalized,sufficient
def save_table(name,records):
    with (root/name).open("w",encoding="utf-8-sig",newline="") as fp:
        writer=csv.DictWriter(fp,fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows(records)

summary=[]; tasks=[]; questions=[]
for r in runs:
    base=dict(retriever=cfg.get("retriever","bm25"),profile=r["profile"],limit=r["limit"],mode=r["mode"])
    detail=read(root/r["profile"]/r["limit"]/r["mode"]/"details.json")
    xs=detail["reads"]
    report=metrics(xs,detail["pairs"])
    for key,v in report.items():
        if key in r:assert r[key]==str(v)
    summary.append({**r,**base,**report})
    for kind in sorted({x["kind"] for x in xs}):
        part=[x for x in xs if x["kind"]==kind]
        tasks.append(dict(**base,task=kind,n=len(part),strict_pct=pct(x["correct"] for x in part),
                          ref_pct=pct(x["ref_coverage"] for x in part),**metrics(part)))
    for x in xs:
        questions.append(dict(**base,block=x["block"],task=x["kind"],question=x["question"],
            gold=json.dumps(x["gold"],ensure_ascii=False),response=json.dumps(x["answer"],ensure_ascii=False),
            strict=x["correct"],normalized=normalized(x),visible=sufficient(x),coverage=x["ref_coverage"]))
save_table("layered.csv",summary)
save_table("layered_tasks.csv",tasks)
save_table("layered_questions.csv",questions)
