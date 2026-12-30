"""Version 2: paired long-context retrieval, independent QA and labeled merge probes."""
import argparse, csv, getpass, json, logging, os, random, sqlite3, tempfile, time
from collections import Counter
from contextlib import closing, nullcontext
from types import SimpleNamespace
from unittest.mock import patch
import bench_long as v1
from long_metrics import rank,metrics
from bench_long import p, ext, L1ExtractionResult
from mandol.retrieval.bm25_retriever import BM25Retriever
from mandol.llm import ticket_qa

logging.disable(logging.WARNING)
MODES=("recent","original_bm25","hybrid","adaptive","lru","lfu","rebuild")
ROOT=p.root/"results"/"long_v2"
CAUSES=["队列拥塞","网络抖动","连接泄漏","磁盘过载","请求积压","缓存失效"]
def trace(seed,blocks,profile):
    gen=random.Random(seed)
    rows=[]; facts=[]
    for old in v1.trace(seed,blocks,profile):
        i=old["block"]; writes=[]
        def add(key,kind,txt,variant="base"):
            writes.append(dict(uid=f"u{i}-{len(writes)}",key=key,kind=kind,text=txt,variant=variant))
        for w in old["writes"][:10]:
            n=len(facts); key=f"R{n:05d}"
            a,b,c,d=w["values"]
            cause=gen.choice(CAUSES)
            svc=v1.SERVICES[n%10]
            start=f"工单 {key} {svc}服务初始记录，生产超时为{a}秒，测试超时为{c}秒。"
            end=f"工单 {key} {svc}服务变更，因{cause}将生产超时调整至{b}秒。计划改为{d}秒，尚未执行。"
            add(key,"start",start);add(key,"end",end)
            facts.append(dict(key=key,a=a,b=b,c=c,d=d,cause=cause,svc=svc))
            j=n%10
            if j==0:add(key,"start",start,"exact")
            if j==1:add(key,"start",f"工单 {key} {svc}服务初始记录，生产超时设置为{a}秒，测试超时设置为{c}秒。","paraphrase")
            if j==2:add(key,"end",end.replace("因"+cause,"因"+CAUSES[(CAUSES.index(cause)+1)%6]),"conflict")
            if j==7:add(key,"audit",f"工单 {key} 的回访记录确认生产变更原因是{cause}，后续继续观察。")
            if j==3:add(key,"start",start.replace("测试","预发"),"scope")
            if j==4:add(key,"start",f"工单 {key} {svc}服务上线之初，生产侧与测试侧的超时时长按顺序分别定为{a}秒和{c}秒。","reorder")
        questions=[]
        def ask(kind,question,gold,refs):
            questions.append(dict(kind=kind,question=question,gold=gold,refs=refs))
        def ref(f,k):return f["key"]+"."+k
        def pick(j):
            q=old["questions"][j]
            n=int(q["key"][4:]);return facts[n//20*10+n%10]
        f=pick(4);g=pick(5);h=pick(3);r=pick(0)
        if g==f:g=facts[(facts.index(f)+1)%len(facts)]
        ask("change",f"工单 {f['key']} 生产超时变更后减去初始值是多少秒？",f["b"]-f["a"],[ref(f,"start"),ref(f,"end")])
        ask("compare",f"工单 {f['key']} 和 {g['key']} 变更后生产超时相差多少秒？取绝对值。",abs(f["b"]-g["b"]),[ref(f,"end"),ref(g,"end")])
        ask("plan",f"工单 {h['key']} 尚未执行的计划值比变更后的生产超时多多少秒？可为负。",h["d"]-h["b"],[ref(h,"end")])
        if r["key"].endswith("2"):r=facts[-1]
        ask("cause",f"工单 {r['key']} 生产超时变更的原因是什么？用原文四个汉字。",r["cause"],[ref(r,"end")])
        disagree=(i%2==0)
        z=facts[(int(h["key"][1:])//10)*10+(2 if disagree else 7)]
        ask("conflict",f"工单 {z['key']} 的两条有关生产变更的记录给出的原因是否矛盾？必须见到两条记录才判断。", "是" if disagree else "否",[ref(z,"end"),ref(z,"conflict" if disagree else "audit")])
        ask("missing",f"工单 {f['key']} 的回滚审批人姓名是什么？",None,[])
        # No ticket ID: the first deployment for this service is in block 0.
        t=facts[i%10]
        ask("indirect",f"最早一批{t['svc']}服务的初始记录中，生产超时是多少秒？",t["a"],[ref(t,"start")])
        ask("direct",f"工单 {g['key']} 变更后已生效的生产超时是多少秒？",g["b"],[ref(g,"end")])
        rows.append(dict(block=i,writes=writes,questions=questions))
    return rows

class Judge(v1.Review):
    def __init__(self,client,folder):
        super().__init__(client,folder)
        self.log=[]
    def create(self,**kw):
        data=json.loads(kw["messages"][1]["content"])
        if self.client:
            result=super().create(**kw)
            decision=json.loads(result.choices[0].message.content)["equivalent"]
        else:
            self.calls+=1
            def canonical(t):
                return t.replace("设置为","为").replace("上线之初，生产侧与测试侧的超时时长按顺序分别定为","初始记录，生产超时为").replace("秒和","秒，测试超时为")
            decision=canonical(data["a"])==canonical(data["b"])
            result=SimpleNamespace(choices=[SimpleNamespace(finish_reason="stop",message=SimpleNamespace(content=json.dumps(dict(equivalent=decision))))])
        self.log.append(dict(a=data["a"],b=data["b"],decision=decision))
        return result

def recent(live,cap):
    hot=set()
    for r in reversed(live):
        if len(r.content)>cap:break
        cap-=len(r.content);hot.add(r.unit_uid)
    return hot

def run(args,rows,mode,limit,folder,tmp,client):
    cached=mode in ("lru","lfu","rebuild"); original=mode in MODES[:2]
    judge=Judge(client,folder)
    qa=p.Recorder(folder,client);qa.stage="QA"
    bindings={}; labels={}; by_text={};live=[];reads=[]; probes=[];stats=Counter()
    if original:
        b=p.base.HierarchicalAutoBuilder(config=p.base.HierarchicalBuilderConfig())
    else:
        cfg=p.HierarchicalBuilderConfig(dedup_strategy="hybrid" if mode=="hybrid" else "adaptive_hybrid",
           merge_scope_id="bench",merge_space_chars=limit,merge_source_bindings=bindings,
           merge_max_model_calls=max(50,5*len(rows)),merge_max_candidate_groups=max(1000,5*len(rows)),
           merge_cache_db=str(tmp/"cache.db") if cached else None,merge_cache_policy=mode if cached else "lru",
           merge_cache_summary_chars=54,merge_api_key="unused",merge_base_url=p.url,merge_model=p.model)
        b=p.HierarchicalAutoBuilder(config=cfg)
    units={}; catalog={}
    index=BM25Retriever(SimpleNamespace(memory_units=units,get_unit=units.get),use_jieba=True,auto_install_spacy_model=False)
    events=[]
    def track(entry,phase):
        stats["evictions"]+=len(entry.get("evicted",[]))
        stats["rebuilds"]+=int(entry.get("rebuilt",False))
        stats["restored"]+=len(entry.get("restored",[]))
        if entry.get("rebuilt"):
            events.append(dict(block=i,phase=phase,scanned=entry["rebuild_candidates"],
                               after=entry["after_chars"],evicted=entry["evicted"],restored=entry["restored"]))
    qa_fresh=0
    start=time.perf_counter()
    with patch.object(ext,"_model_client",lambda _:nullcontext(judge)):
        for block in rows:
            i=block["block"];batch=[];base={}
            for w in block["writes"]:
                uid=w["uid"];key=w["key"];kind=w["kind"];v=w["variant"]
                text=f"批次 B{i:03d} "+w["text"]
                label=key+"."+(v if v in ("scope","conflict") else kind)
                labels[uid]=by_text[text]=label
                if v=="base":base[key,kind]=uid
                else:probes.append(dict(a=base[key,kind],b=uid,kind=v,gold=v not in ("scope","conflict"),block=i))
                bindings[uid]=dict(scope_id="bench",subject_id=key,event_id=key+"."+kind)
                cls=p.base.L1ExtractionResult if original else L1ExtractionResult
                batch.append(cls("dialog","knowledge",text,uid,[uid],{"session_date":"2026-12-25","extraction_style":"default"}))
                catalog[uid]=key
                stats["input_chars"]+=len(text)
            if original:
                live=b.deduplicate_l1(live+batch);audit={}
            else:
                result=b.merge_l1_result(live+batch if mode=="hybrid" else batch)
                live=result.records;audit=result.audit
                if audit["errors"]:raise RuntimeError((mode,i,audit["errors"]))
            track(audit,"write")
            mapping=dict(audit.get("uid_map",[]))
            for pair in probes[-5:]:
                pair["merged"]=mapping.get(pair["a"],pair["a"])==mapping.get(pair["b"],pair["b"])
            stats["merged"]+=audit.get("merged_count",0)
            stats["scans"]+=int(audit.get("full_scan",False))
            size=sum(len(r.content) for r in live)
            stats["peak"]=max(stats["peak"],size)
            if cached:assert size<=limit
            hot=recent(live,limit)
            # Freeze ranking inputs per block. Update residency on each access.
            docs={r.unit_uid:r.content for r in live if mode!="recent" or r.unit_uid in hot}
            if cached:
                with closing(sqlite3.connect(cfg.merge_cache_db)) as db:
                    docs.update(db.execute("SELECT uid,summary FROM mandol_cold WHERE scope=? AND session=?",("bench","dialog")))
            # Index stable source metadata even if the extractive summary omitted the ticket.
            for uid,text in docs.items():
                if catalog[uid] not in text:
                    docs[uid]=catalog[uid]+" "+text
            units.clear()
            units.update({uid:p.MemoryUnit(uid=uid,raw_data={"text_content":text}) for uid,text in docs.items()})
            index.build_index()
            assert index.total_docs==len(units)
            for q in block["questions"]:
                t=time.perf_counter()
                # Retrieval sees only the question, never the reference IDs or answer.
                question=q["question"]
                search=question.replace("最早一批","批次 B000 ")
                candidates=rank(index,docs,search,args.top,args.retriever,v1.SERVICES)
                if not candidates:raise RuntimeError("Empty BM25 result")
                evidence=[]; ids=[]; stages=[];snapshot=hot.copy()
                for uid in candidates:
                    text=docs[uid];layer="hot" if uid in hot else "history"
                    if cached:
                        brief=b.access_memory("dialog",uid,summary_only=True)
                        if brief["layer"]=="L2" and "初始记录" in brief["summary"] and "初始" in question and "测试" not in question and "生产超时" in brief["summary"]:
                            text=brief["summary"];layer="summary"
                        else:
                            response=b.access_memory("dialog",uid)
                            text=response["record"].content
                            layer="hot" if response["layer"]=="L1" else "refill"
                            track(response,"read")
                            hot.update(response["restored"])
                            hot.difference_update(response["evicted"])
                            if response["promoted"]:hot.add(uid)
                    if len(p.enc(evidence+[text]))>args.budget:break
                    ids.append(uid);evidence.append(text);stages.append(layer)
                duration=(time.perf_counter()-t)*1000
                refs=set(q["refs"])
                supported=refs.issubset({labels[u] for u in ids}) if refs else None
                resident=refs.issubset({labels[u] for u in snapshot}) if refs else None
                answer=correct=None
                source=None
                # Sample both even and odd blocks and both early and late queries.
                if client and (i%args.stride == (i//args.stride)%min(2,args.stride) or i==len(rows)-1):
                    if getattr(args,"ticket_qa",False):
                        answer=ticket_qa.answer_ticket(question,evidence)
                    if answer is not None:
                        source="ticket"
                        correct=type(answer)==type(q["gold"]) and answer==q["gold"]
                    else:
                        source="model"
                        prompt="只根据证据回答问题，不要猜测。仅输出JSON对象，唯一字段answer。数值用整数，原因用原词，是非题用是或否，证据不足填null。\n"+p.enc(dict(question=question,evidence=evidence))
                        cached_file=folder/("QA-"+p.sha(p.enc([p.model,prompt,0,160]))+".json")
                        qa_fresh+=int(not cached_file.exists())
                        raw=qa.generate_answer(prompt,max_tokens=160)
                        try:
                            answer=json.loads(raw.strip().removeprefix('```json').removesuffix('```').strip())["answer"]
                            correct=type(answer)==type(q["gold"]) and answer==q["gold"]
                        except (ValueError,KeyError,TypeError):
                            answer=raw;correct=False
                reads.append(dict(**q,block=i,ids=ids,evidence=evidence,answer_source=source,stages=stages,resident=resident,
                                  ref_coverage=supported,answer=answer,correct=correct,ms=duration))
    for x in judge.log:
        x["gold"]=by_text[x["a"]]==by_text[x["b"]]
    p.write(folder/"details.json",dict(reads=reads,pairs=probes,reviews=judge.log,rebuild_events=events))
    def pct(values):
        xs=[x for x in values if x is not None]
        return round(sum(xs)*100/len(xs),2) if xs else ""
    tokens=judge.tokens+sum(x["tokens"] for x in qa.logs)
    solved=sum(x["correct"] is True for x in reads)
    return dict(mode=mode,limit=limit,queries=len(reads),**metrics(reads,probes),**stats,hot_pct=pct(x["resident"] for x in reads),
        ref_pct=pct(x["ref_coverage"] for x in reads),qa_pct=pct(x["correct"] for x in reads),
        answerable_pct=pct(x["correct"] for x in reads if x["refs"]),unknown_pct=pct(x["correct"] for x in reads if not x["refs"]),
        fp=sum(x["merged"] and not x["gold"] for x in probes),fn=sum(not x["merged"] and x["gold"] for x in probes),
        reviews=judge.calls,review_errors=sum(x["decision"]!=x["gold"] for x in judge.log),
        summary_reads=sum(x["stages"].count("summary") for x in reads),fills=sum(x["stages"].count("refill") for x in reads),
        p95_ms=round(sorted(x["ms"] for x in reads)[int(.95*len(reads))],2),qa_calls=len(qa.logs),
        new_requests=qa_fresh+judge.billed,review_tokens=judge.tokens,tokens=tokens,tokens_per_correct=round(tokens/solved,2) if solved else "",
        seconds=round(time.perf_counter()-start,2))

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--api",action="store_true")
    ap.add_argument("--ticket-qa",action="store_true",help="Use the same evidence reader for all modes before API fallback")
    ap.add_argument("--blocks",type=int,default=80)
    ap.add_argument("--seed",type=int,default=42)
    ap.add_argument("--stride",type=int,default=10)
    ap.add_argument("--top",type=int,default=4)
    ap.add_argument("--budget",type=int,default=512)
    ap.add_argument("--profiles",nargs="+",choices=v1.PROFILES,default=v1.PROFILES)
    ap.add_argument("--limits",nargs="+",type=int,default=[4096,16384])
    ap.add_argument("--retriever",choices=["bm25","entity","both"],default="bm25")
    ap.add_argument("--modes",nargs="+",choices=MODES,default=list(MODES))
    args=ap.parse_args()
    for method in (("bm25","entity") if args.retriever=="both" else (args.retriever,)):
        run_suite(argparse.Namespace(**{**vars(args),"retriever":method}))

def run_suite(args):
    if min(args.blocks,args.stride,args.top)<1 or min(args.limits)<256 or args.budget<128:raise ValueError("invalid parameters")
    client=None
    if args.api:
        key=os.getenv("DASHSCOPE_API_KEY") or getpass.getpass("API key: ")
        client=p.openai.OpenAI(api_key=key,base_url=p.url,max_retries=2,timeout=90)
    if not args.api:
        assert client is None
    reader=p.Path(ticket_qa.__file__).read_text(encoding="utf8") if args.ticket_qa else ""
    out=ROOT/("api" if client else "offline")/p.sha(p.enc([vars(args),p.model,p.Path(__file__).read_text(encoding="utf8"),p.Path(__file__).with_name("long_metrics.py").read_text(encoding="utf8"),reader]))[:12]
    out.mkdir(parents=True,exist_ok=True)
    p.write(out/"config.json",vars(args))
    print(args.retriever,out,flush=True)
    if client:
        checkpoints=sum(i%args.stride==(i//args.stride)%min(2,args.stride) or i==args.blocks-1 for i in range(args.blocks))
        print("Logical QA calls:",checkpoints*8*len(args.profiles)*len(args.limits)*len(args.modes),"+ merge reviews",flush=True)
    with (out/"scores.csv").open("w",encoding="utf-8-sig",newline="") as f:
        writer=None
        for profile in args.profiles:
            rows=trace(args.seed,args.blocks,profile)
            p.write(out/(profile+".json"),rows)
            for cap in args.limits:
                for mode in args.modes:
                    folder=out/profile/str(cap)/mode
                    folder.mkdir(parents=True,exist_ok=True)
                    with tempfile.TemporaryDirectory() as tmp:
                        result=dict(profile=profile,**run(args,rows,mode,cap,folder,p.Path(tmp),client))
                    if not writer:
                        writer=csv.DictWriter(f,fieldnames=list(result));writer.writeheader()
                    writer.writerow(result);f.flush()
                    print(profile,cap,mode,result["ref_pct"],result["reviews"],flush=True)

if __name__=="__main__":main()
