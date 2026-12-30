"""Replay controlled L1 traces. Network access only with --api."""
import argparse, csv, getpass, json, os, random, re, tempfile, time
from collections import Counter
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import patch
import run_pipeline38 as p
from mandol.auto_builder.hierarchical_builder import L1ExtractionResult
from mandol.auto_builder import l1_merge_extended as ext

MODES = ("original","hybrid","adaptive","lru","lfu")
PROFILES = ("stable","shift","scan")
FIELDS = ["历史生产","当前生产","测试环境","计划生产"]
SERVICES = "订单 支付 物流 库存 搜索 结算 消息 推荐 网关 审计".split()
ROOT = p.root/"results"/"long_memory"
def trace(seed, blocks, profile):
    rng=random.Random(seed)
    q=random.Random(seed+PROFILES.index(profile)+1)
    rows=[]
    for i in range(blocks):
        writes=[]
        for j in range(20):
            n=i*20+j
            key=f"发布单R{n:05d}"
            name=SERVICES[n%10]
            values=rng.sample(range(10,990),4)
            a,b,c,d=values
            topic=f"{name}服务的接口超时"
            core=f"{key}，{topic}，历史生产={a}秒，当前生产={b}秒，测试环境={c}秒，计划生产={d}秒。"
            note=rng.choice(["灰度发布完成，暂时没有收到业务侧异常反馈","夜间巡检已结束，变更记录已同步至交接清单","新版本已完成验收，负责人要求下周继续检查延迟"])
            text=core+note+"。目前只确认了生产变更，计划中的值尚未生效。"
            writes.append(dict(key=key,text=text,role="new",values=values))
        for j in (2,5,9,15):
            writes.append(dict(writes[j],role="repeat"))
        z=writes[12]
        writes.append(dict(z, role="rewrite", text=z["text"].split("。")[0]+"。该计划尚未生效，线上已按当前值运行。"))
        questions=[]
        for k in range(10):
            if k<2:
                n=i*20+q.randrange(20); kind="recent"
            elif k<4:
                n=q.randrange(max(1,i*20));kind="history"
            elif profile=="scan":
                n=(i*6+k-4)%((i+1)*20);kind="scan"
            else:
                offset=(i//5)*100 if profile=="shift" else 0
                n=offset+q.choice([0,0,0,1,1,3,4,6]);kind="hot"
            field=FIELDS[(i+k)%4]
            key=f"发布单R{n:05d}"
            source=(writes if n//20==i else rows[n//20]["writes"])[n%20]
            questions.append(dict(key=key,kind=kind,field=field,age=i-n//20,
                question=f"{key}中{field}的接口超时是多少秒？",gold=source["values"][FIELDS.index(field)]))
        rows.append(dict(block=i,writes=writes,questions=questions))
    return rows

def value(text,field):
    hit=re.search(field+r"=(\d+)秒",text)
    return int(hit[1]) if hit else None

class Review:
    def __init__(self,client,folder):
        self.client=client
        self.folder=folder
        self.chat=SimpleNamespace(completions=self)
        self.calls=self.tokens=self.billed=0
    def create(self,**kw):
        self.calls+=1
        if self.client:
            f=self.folder/("merge-"+p.sha(p.enc(kw))+".json")
            if not f.exists():
                r=self.client.chat.completions.create(**kw,extra_body={"enable_thinking":False})
                if r.choices[0].finish_reason!="stop":raise ValueError("Incomplete review")
                p.write(f,dict(text=r.choices[0].message.content,tokens=r.usage.total_tokens))
                self.billed+=1
            result=json.loads(f.read_bytes())
            self.tokens+=result["tokens"]
            answer=result["text"]
        else:
            obj=json.loads(kw["messages"][1]["content"])
            # Fixture only: equality of the complete structured release sentence.
            answer=json.dumps(dict(equivalent=obj["a"].split("。")[0]==obj["b"].split("。")[0]))
        return SimpleNamespace(choices=[SimpleNamespace(finish_reason="stop",message=SimpleNamespace(content=answer))])

def trial(rows,mode,limit,folder,client,tmp):
    cached=mode in ("lru","lfu")
    baseline=mode=="original"
    review=Review(client,folder)
    qa=p.Recorder(folder,client);qa.stage="QA"
    bindings={}
    if baseline:
        builder=p.base.HierarchicalAutoBuilder(config=p.base.HierarchicalBuilderConfig())
    else:
        cfg=p.HierarchicalBuilderConfig(dedup_strategy="hybrid" if mode=="hybrid" else "adaptive_hybrid",
            merge_scope_id="bench",merge_source_bindings=bindings,merge_space_chars=limit,
            merge_cache_db=str(tmp/"window.db") if cached else None,merge_cache_summary_chars=80,
            merge_cache_policy=mode if cached else "lru",merge_api_key="unused",merge_base_url=p.url,merge_model=p.model)
        builder=p.HierarchicalAutoBuilder(config=cfg)
    live=[]; totals=Counter(); logs=[]; start=time.perf_counter()
    with patch.object(ext,"_model_client",lambda _:nullcontext(review)):
        for block in rows:
            batch=[]
            for j,w in enumerate(block["writes"]):
                uid=f"b{block['block']}-{j}"
                bindings[uid]=dict(scope_id="bench",subject_id=w["key"],event_id=w["key"])
                cls=p.base.L1ExtractionResult if baseline else L1ExtractionResult
                batch.append(cls("dialog","knowledge",w["text"],uid,[uid],{"extraction_style":"default"}))
                totals["input_chars"]+=len(w["text"])
            if baseline:
                live=builder.deduplicate_l1(live+batch)
                audit={}
            else:
                result=builder.merge_l1_result(live+batch if mode=="hybrid" else batch)
                live=result.records;audit=result.audit
                if audit["errors"]:raise RuntimeError((mode,block["block"],audit["errors"]))
            size=sum(len(r.content) for r in live)
            totals["peak"]=max(totals["peak"],size)
            totals["over_blocks"]+=size>limit
            totals["merged"]+=audit.get("merged_count",0)
            totals["scans"]+=int(audit.get("full_scan",False))
            totals["evictions"]+=len(audit.get("evicted",[]))
            if cached:assert size<=limit
            # Identical recent-first visibility cap, without deleting unbounded baselines.
            def visible():
                used=0; view=[]
                for r in reversed(live):
                    if used+len(r.content)>limit:break
                    used+=len(r.content);view.append(r)
                return view
            view=visible()
            items=[]
            for q in block["questions"]:
                key=q["key"]
                hit=next((r for r in view if key in r.content),None)
                layer="hot" if hit else "miss"
                evidence=hit.content if hit else ""
                if cached:
                    if hit:
                        builder.access_memory("dialog",hit.unit_uid)
                    else:
                        page=builder.archive_l2("dialog",query=key,budget=256)
                        if page:
                            uid=page.source_l1_uids[0]
                            brief=builder.access_memory("dialog",uid,summary_only=True)["summary"]
                            # Alternate compact and full reads independently of the gold answer.
                            if q["field"]=="当前生产" and value(brief,q["field"]) is not None:
                                evidence=brief;layer="summary"
                            else:
                                read=builder.access_memory("dialog",uid)
                                evidence=read["record"].content;layer="refill"
                                totals["evictions"]+=len(read["evicted"])
                                live=builder.summary_cache.load(("bench","dialog"))[0][0]
                                view=visible()
                elif not hit:
                    # Separate unrestricted diagnostic; these bytes are not sent to QA.
                    totals["outside"]+=any(key in r.content for r in live)
                totals[layer]+=1
                items.append(dict(**q,layer=layer,evidence=evidence,parsed=value(evidence,q["field"])))
            if client:
                prompt="按顺序仅根据各自的证据回答每个问题。证据为空填null。只输出整数秒数或null组成的JSON数组。"+p.enc([[x["question"],x["evidence"]] for x in items])
                raw=qa.generate_answer(prompt,max_tokens=512)
                answers=json.loads(raw.strip().removeprefix("```json").removesuffix("```").strip())
                if not isinstance(answers,list) or len(answers)!=len(items):raise ValueError("Bad QA batch")
            else:answers=[x["parsed"] for x in items]
            for x,a in zip(items,answers):
                x.update(answer=a,correct=str(a)==str(x["gold"]),block=block["block"],chars=size)
                totals["correct"]+=x["correct"]
                totals["supported"]+=x["parsed"]==x["gold"]
                logs.append(x)
    p.write(folder/"reads.json",logs)
    return dict(mode=mode,limit=limit,questions=len(logs),hit_pct=round(100*totals["hot"]/len(logs),2),
        score_pct=round(100*totals["correct"]/len(logs),2),**{k:totals[k] for k in
        "input_chars peak over_blocks hot summary refill miss outside supported merged scans evictions".split()},
        reviews=review.calls,qa_calls=len(qa.logs),tokens=review.tokens+sum(l["tokens"] for l in qa.logs),
        db_bytes=(tmp/"window.db").stat().st_size if cached else 0,seconds=round(time.perf_counter()-start,3))

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--api",action="store_true")
    ap.add_argument("--blocks",type=int,default=40)
    ap.add_argument("--seed",type=int,default=42)
    ap.add_argument("--limits",type=int,nargs="+",default=[4096,16384])
    ap.add_argument("--profiles",choices=PROFILES,nargs="+",default=PROFILES)
    a=ap.parse_args()
    if not 1<=a.blocks<=500 or min(a.limits)<256:ap.error("1..500 blocks, limit >=256")
    client=None
    if a.api:
        key=os.getenv("DASHSCOPE_API_KEY") or getpass.getpass("API key: ")
        client=p.openai.OpenAI(api_key=key,base_url=p.url,timeout=90,max_retries=2)
    base=ROOT/("api" if client else "offline")/f"seed{a.seed}-b{a.blocks}"
    base.mkdir(parents=True,exist_ok=True)
    out=base/("scores-"+"-".join(a.profiles)+"-"+"-".join(map(str,a.limits))+".csv")
    print(out,flush=True)
    with out.open("w",encoding="utf-8-sig",newline="") as fp:
        writer=None
        for profile in a.profiles:
            rows=trace(a.seed,a.blocks,profile)
            p.write(base/(profile+".json"),rows)
            for limit in a.limits:
                for mode in MODES:
                    folder=base/profile/str(limit)/mode
                    folder.mkdir(parents=True,exist_ok=True)
                    with tempfile.TemporaryDirectory() as tmp:
                        row=dict(profile=profile,**trial(rows,mode,limit,folder,client,p.Path(tmp)))
                    if not writer:
                        writer=csv.DictWriter(fp,fieldnames=list(row));writer.writeheader()
                    writer.writerow(row);fp.flush()
                    print(profile,limit,mode,row["hit_pct"],row["score_pct"],row["reviews"],flush=True)
if __name__=="__main__":main()
