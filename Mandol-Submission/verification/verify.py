"""Run with Python 3.10+ from the extracted folder. No packages or API key needed."""
import csv,json
from pathlib import Path
root=Path(__file__).resolve().parent
def table(name):
    with (root/name).open(encoding='utf-8-sig') as f:return list(csv.DictReader(f))
data=json.loads((root/'records.json').read_text('utf8'))
assert len(data)==120
for row in table('scores.csv'):
    mode=row['mode']
    hits=[d['A'][mode] for d in data]
    assert [sum(col) for col in zip(*hits)]==[int(row['field_'+str(i)]) for i in range(1,5)]
    assert sum(map(all,hits))==int(row['all_correct'])
    print('A',mode,sum(map(sum,hits)),sum(map(all,hits)),int(row['build_tokens'])+int(row['qa_tokens']))
q=[(d['A']['hybrid_l1'],d['A']['hybrid']) for d in data]
assert [sum(not a[i] and b[i] for a,b in q) for i in range(4)]==[22,8,2,8]
assert [sum(a[i] and not b[i] for a,b in q) for i in range(4)]==[3,6,9,0]
for row in table('pairs.csv'):
    m=row['mode']
    pairs=[(d['equivalent'],*d['B'][m]) for d in data]
    a=sum(bool(v and not g and y) for g,v,y in pairs)
    b=sum(bool(v and g and not y) for g,v,y in pairs)
    c=sum(not v for g,v,y in pairs)
    assert [a,b,c]==[int(row[k]) for k in ('fp','fn','invalid')]
    print('B',m,a,b,c)
assert [x['variant'] for x in data if x['equivalent'] and x['B']['hybrid']==[True,False]]==[3]*10
def stable(row):return row['profile']=='stable' and row['limit']=='4096'
rows=table('layered.csv')
assert len(rows)==42 and sum(int(x['queries']) for x in rows)==13440
r={x['mode']:x for x in rows if stable(x)}
def num(m,k):return float(r[m][k])
for m,k,n in [('adaptive','reviews','hybrid'),('lfu','peak','original_bm25')]:
    print('C',k,'reduction (%)',round(100*(1-num(m,k)/num(n,k)),2))
print('C P95 ratio',round(num('lfu','p95_ms')/num('original_bm25','p95_ms'),2))
qa=table('questions.csv')
assert len(qa)==2016
def scored(m):return {(x['block'],x['task'],x['question']):x['strict'] for x in qa if stable(x) and x['mode']==m}
x=scored('lfu')
assert len(x)==48 and x==scored('original_bm25') and list(x.values()).count('True')==42
assert sum(k[1]=='conflict' and v=='False' for k,v in x.items())==5
print('All checks passed')
for row in rows:
    if row["mode"] in ("hybrid", "adaptive"):
        expect = (860,40,0,49752) if row["mode"]=="hybrid" else ((122,2,0,47883) if row["limit"]=="4096" else (130,10,0,47883))
        assert tuple(int(row[k]) for k in ("reviews","fn","fp","peak"))==expect
print("Section 2.7 verified")

import csv
from pathlib import Path
def readtable(name):
 with Path(__file__).with_name(name+'.csv').open(encoding='utf8') as f:return list(csv.DictReader(f))
a=readtable('ablation')
assert len(a)==8
for i,r in enumerate(a):
 assert (int(r['limit']),int(r['incremental']),int(r['dynamic']))==((4096,16384)[i//4],i%2,i%4//2)
 assert (int(r['comparisons']),int(r['reviews']),int(r['fn']))==[(2540,860,40),(206,82,40),(1763,900,2),(206,122,2),(2540,860,40),(230,90,40),(1815,900,10),(230,130,10)][i]
 assert int(r['fp'])==0 and int(r['probes'])==200
for g,t in dict(edited=(4,567,65),src=(19,3125,0),tests=(15,1343,0),examples=(8,458,0),experiment=(5,861,0)).items():
 q=[r for r in readtable('scope') if r['group']==g]
 assert (len(q),sum(int(r['added']) for r in q),sum(int(r['deleted']) for r in q))==t
print('Sections 1.4 and 4.6 verified')
