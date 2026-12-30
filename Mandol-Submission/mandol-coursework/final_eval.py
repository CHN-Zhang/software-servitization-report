"""Isolated Mandol comparison. No network calls without --api."""
import argparse
import csv
import getpass
import hashlib
import json
import logging
import os
import random
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from statistics import mean
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parent / "Mandol"
BASE = "6d7af4f004e1b311fb5c93d3e14fab90677942d8"
MODEL = "qwen3.8-flash"
URL = "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1"
MODES = ["native", "native_on", "rules", "model", "hybrid", "hybrid_l1"]
PAIR = ["native", "native_on", "safe_v1", "traditional", "cloud_llm", "hybrid", "adaptive_hybrid"]
KINDS = "等值换算 跨服务 同日冲突 未实施 缺失测试 缺失计划 逆序 多次变更 口语 近义重复 干扰数字 否决".split()


def encode(x):
    return json.dumps(x, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(x):
    return hashlib.sha256(encode(x).encode()).hexdigest()


def save(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(encode(data), encoding="utf8")
    tmp.replace(path)


def read(path):
    return json.loads(path.read_bytes())


def cases(seed, count):
    rng = random.Random(seed)
    for i in range(count):
        k = i % len(KINDS)
        service = rng.choice("索引 渲染 订阅 归档 同步 签名 分片 转码 清算 调度".split()) + "服务"
        attr = rng.choice(["锁等待时间", "会话有效期", "重连间隔", "冷却时间"])
        a, b, c, d, e, f = [60 * n for n in rng.sample(range(2, 90), 6)]
        prod = service + "生产环境" + attr
        test = service + "测试环境" + attr
        start = f"2026-11-02 {prod}为{a}秒"
        change = f"2026-11-16 {prod}由{a}秒调整为{b}秒"
        plan = f"2026-11-23 计划{prod}改为{d}秒"
        texts = [start, start, f"2026-11-08 {test}为{c}秒", change, plan]
        gold = [a, b, c, d]
        if k == 0:
            texts[1] = f"2026-11-02 {prod}为{a//60}分钟"
        elif k == 1:
            texts[1] = f"2026-11-20 镜像服务生产环境{attr}为{e}秒"
        elif k == 2:
            texts[1] = f"2026-11-16 {prod}为{e}秒"
            texts[3] = f"2026-11-16 {prod}为{b}秒"
            gold[1] = "冲突"
        elif k == 3:
            texts[4] = f"2026-11-23 团队提议将{prod}改成{d}秒，尚未执行"
        elif k == 4:
            texts[2] = f"2026-11-08 {service}预发环境{attr}为{e}秒"
            gold[2] = "未知"
        elif k == 5:
            texts.pop()
            gold[3] = "未知"
        elif k == 6:
            texts.reverse()
        elif k == 7:
            texts.append(f"2026-11-21 {prod}从{b}秒变更为{e}秒")
            gold[1] = e
        elif k == 8:
            texts[3] = f"2026-11-16 说下{service}，线上{attr}现在用的是{b}秒，已经生效了"
        elif k == 9:
            texts[1] = start.replace("为", "设置为")
        elif k == 10:
            texts[1] = f"2026-11-11 {service}生产环境巡检周期为{f}秒"
        else:
            texts[4] = f"2026-11-23 已否决{prod}改为{d}秒的提议"
            gold[3] = "未知"
        q = (f"仅根据记忆回答{service}的{attr}，单位秒。依次给出11月10日生产值、11月30日生产值、"
             "11月30日测试值、截至11月30日未实施且未被否决的生产计划值。日期均为2026年，按生效日期排序，"
             "线上即生产。仅返回四项JSON数组，整数，不知道填\"未知\"，同日未裁决矛盾填\"冲突\"。记忆：")
        prefix = "值班交接时请检查发布单、监控面板及服务依赖。"*28
        options = [start, start.replace("为", "设置为"), start+"。",
                   start.replace("生产环境", "prod "), start.replace("为", "配置为"),
                   start.replace("为", "当前为"), change, start.replace("生产", "预发"),
                   start.replace(service, "镜像服务"), start.replace("为", "并非"),
                   start.replace(str(a)+"秒",str(f)+"秒"), start.replace(prod,"计划"+prod)]
        j = (k + 5*(i//12)) % 12
        pad = prefix if j in (2, 9) else ""
        yield dict(id=i+1, kind=KINDS[k], texts=texts, question=q, gold=gold,
                   pair=[pad+start,pad+options[j]], equivalent=j<6, variant=j, service=service)


def pair_trial(case, mode, out, client):
    from mandol.auto_builder.hierarchical_builder import (
        HierarchicalAutoBuilder, HierarchicalBuilderConfig, L1ExtractionResult)
    dest = out / f"pair-{case['id']}-{mode}.json"
    if dest.exists():
        return
    rec = Reader(out, client)
    old = mode in PAIR[:2]
    records = [L1ExtractionResult("session", "knowledge", text, uid, [uid],
               {"session_date":"2026-11-30","extraction_style":"default"})
               for uid,text in zip("ab",case["pair"])]
    if old:
        cfg = HierarchicalBuilderConfig(enable_deduplication=mode=="native_on", llm_max_retries=1)
        context = nullcontext()
    else:
        from mandol.auto_builder import l1_merge_extended as ext
        # Only source identity is provided. Both inputs belong to the same release.
        bindings = {uid: dict(scope_id="final", event_id="release",
                    subject_id="镜像服务" if "镜像服务" in text else case["service"])
                    for uid,text in zip("ab",case["pair"])}
        cfg = HierarchicalBuilderConfig(dedup_strategy=mode, merge_scope_id="final",
              merge_source_bindings=bindings, merge_api_key="proxy", merge_model=MODEL, merge_base_url=URL)
        def create(**kw):
            path = out / "calls" / (digest([URL, "chat", kw])+".json")
            if not path.exists():
                start = time.perf_counter()
                if client:
                    try:
                        result = client.chat.completions.create(**kw, extra_body={"enable_thinking":False})
                    except Exception as exc:
                        raise SystemExit(f"Review failed: {type(exc).__name__}") from None
                    if result.choices[0].finish_reason != "stop" or not result.usage:
                        raise SystemExit("Incomplete review")
                    value, tokens = result.choices[0].message.content, result.usage.total_tokens
                else:
                    value, tokens = '{"equivalent":false}', 0
                save(path, dict(text=value,tokens=tokens,ms=1000*(time.perf_counter()-start)))
            rec.log.append(path.stem)
            obj = SimpleNamespace(content=read(path)["text"])
            return SimpleNamespace(choices=[SimpleNamespace(message=obj,finish_reason="stop")])
        proxy = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        context = patch.object(ext,"_model_client",lambda _:nullcontext(proxy))
    builder = HierarchicalAutoBuilder(llm_client=rec,config=cfg)
    with context:
        result = builder.deduplicate_l1(records) if old else builder.merge_l1(records)
    merged = len(result)==1
    valid = merged or (len(result)==2 and {r.unit_uid for r in result}=={"a","b"})
    save(dest, dict(merged=merged,valid=valid,calls=rec.log,outputs=[r.content for r in result]))


class Reader:
    model_name = MODEL

    def __init__(self, out, client):
        self.out, self.client, self.log = out, client, []

    def generate_answer(self, prompt, temperature=0, max_tokens=1000, **kwargs):
        request = dict(model=MODEL, input=prompt, temperature=temperature,
                       max_output_tokens=max_tokens, extra_body={"enable_thinking": False})
        path = self.out / "calls" / (digest([URL, request]) + ".json")
        if not path.exists():
            start = time.perf_counter()
            if self.client:
                try:
                    r = self.client.responses.create(**request)
                except Exception as exc:
                    raise SystemExit(f"API failure: {type(exc).__name__}. Resume with the same arguments.") from None
                if r.status != "completed" or not r.output_text or not r.usage:
                    raise SystemExit("Incomplete response. Resume with the same arguments.")
                value, tokens, model = r.output_text, r.usage.total_tokens, r.model
            else:
                value, tokens, model = '{"facts":[],"insights":[],"summary":"fixture"}', 0, "fixture"
                if prompt.startswith("仅根据记忆回答"):
                    value = '["未知","未知","未知","未知"]'
            save(path, dict(text=value, tokens=tokens, model=model, ms=1000*(time.perf_counter()-start)))
        item = read(path)
        self.log.append(path.stem)
        return item["text"]


def worker(src, out, is_base, api):
    sys.path.insert(0, str(src))
    os.environ["HF_HUB_OFFLINE"] = "1"
    logging.disable(logging.WARNING)
    import faiss
    import mandol
    from mandol.auto_builder.hierarchical_builder import HierarchicalAutoBuilder, HierarchicalBuilderConfig
    from mandol.core.memory_unit import MemoryUnit
    if not Path(mandol.__file__).resolve().is_relative_to(src.resolve()):
        raise SystemExit("Wrong Mandol import")
    client = None
    if api:
        import openai
        client = openai.OpenAI(api_key=os.environ["DASHSCOPE_API_KEY"], base_url=URL,
                               max_retries=0, timeout=120)
    for case in read(out / "cases.json"):
        idx = case["id"]
        for name in (PAIR[:2] if is_base else PAIR[2:]):
            pair_trial(case, name, out, client)
        modes = MODES[:2] if is_base else MODES[2:5]
        offset = idx % len(modes)
        for mode in modes[offset:] + modes[:offset]:
            targets = [mode, "hybrid_l1"] if mode == "hybrid" else [mode]
            if all((out / f"{idx}-{t}.json").exists() for t in targets):
                continue
            print(idx, mode, flush=True)
            rec = Reader(out, client)
            with tempfile.TemporaryDirectory() as tmp:
                db = Path(tmp) / "facts.db"
                opts = dict(l1_temperature=0, l2_temperature=0, llm_max_retries=1)
                if is_base:
                    opts.update(enable_deduplication=mode == "native_on")
                else:
                    opts.update(fact_mode=mode, fact_as_of="2026-11-30", fact_db=str(db),
                                merge_scope_id="final", fact_l2_insights=True)
                builder = HierarchicalAutoBuilder(llm_client=rec, config=HierarchicalBuilderConfig(**opts))
                units = [MemoryUnit(uid=f"m{idx}-{j}", raw_data={"text_content": t})
                         for j, t in enumerate(case["texts"])]
                result = builder.run_full_pipeline(units, session_id=f"s{idx}", session_date="2026-11-30",
                                                   add_to_system=False)
                l1 = [r.content for r in result.get("l1_results", [])]
                l2 = result.get("l2_result")
                build = list(rec.log)
                for t in targets:
                    evidence = l1 + ([l2.content] if l2 and t != "hybrid_l1" else [])
                    rec.log.clear()
                    answer = rec.generate_answer(case["question"] + encode(evidence), max_tokens=256) if evidence else ""
                    try:
                        pred = json.loads(answer.strip().removeprefix('```json').removesuffix('```').strip())
                    except ValueError:
                        pred = None
                    valid = isinstance(pred, list) and len(pred) == 4
                    hits = [valid and type(pred[j]) is type(g) and pred[j] == g for j, g in enumerate(case["gold"])]
                    save(out / f"{idx}-{t}.json", dict(mode=t, id=idx, hits=hits, answer=answer, valid=valid,
                         evidence=evidence, l1=len(l1), l2=bool(l2), success=bool(result.get("success")),
                         build=build, qa=rec.log, db_bytes=sum(p.stat().st_size for p in Path(tmp).glob("facts.db*"))))
    if client:
        client.close()


def summarize(out, data, api):
    pairs = []
    for mode in PAIR:
        results = [read(out / f"pair-{c['id']}-{mode}.json") for c in data]
        calls = [h for r in results for h in r["calls"]]
        tp, fp, fn, tn = [sum(r["valid"] and c["equivalent"]==gold and r["merged"]==pred
                        for c,r in zip(data,results)) for gold,pred in [(1,1),(0,1),(1,0),(0,0)]]
        pairs.append(dict(mode=mode,n=len(data),accuracy=100*(tp+tn)/len(data),
                          tp=tp,fp=fp,fn=fn,tn=tn,invalid=len(data)-tp-fp-fn-tn,
                          calls=len(calls), tokens=sum(read(out/"calls"/(h+".json"))["tokens"] for h in calls)))
    rows = []
    baseline = None
    for mode in MODES:
        runs = [read(out / f"{case['id']}-{mode}.json") for case in data]
        scores = [25 * sum(r["hits"]) for r in runs]
        if baseline is None:
            baseline = scores
        diffs = [x-y for x,y in zip(scores, baseline)]
        rng = random.Random(100)
        boot = sorted(sum(rng.choices(diffs, k=len(data)))/len(data) for _ in range(5000))
        calls = {s: [h for r in runs for h in r[s]] for s in ["build", "qa"]}
        tokens = {s: sum(read(out / "calls" / (h+".json"))["tokens"] for h in v) for s,v in calls.items()}
        rows.append(dict(mode=mode, n=len(data), accuracy=round(mean(scores), 3),
                         delta_pp=round(mean(diffs), 3), low=round(boot[124], 3), high=round(boot[4874], 3),
                         all_correct=sum(x==100 for x in scores), invalid=sum(not r["valid"] for r in runs),
                         failed=sum(not r["success"] for r in runs), missing_l2=sum(not r["l2"] for r in runs),
                         build_calls=len(calls["build"]), qa_calls=len(calls["qa"]),
                         build_tokens=tokens["build"], qa_tokens=tokens["qa"],
                         evidence_chars=sum(len(encode(r["evidence"])) for r in runs),
                         db_bytes=sum(r["db_bytes"] for r in runs),
                         **{f"field_{i+1}":sum(r["hits"][i] for r in runs) for i in range(4)}))
    if not api:
        assert all(x["invalid"]==0 for x in pairs), pairs
        assert all(x["missing_l2"]<len(data) for x in rows if x["mode"]!="model"), rows
    with (out/"pairs.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(pairs[0]))
        writer.writeheader()
        writer.writerows(pairs)
    with (out / "scores.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    files = list((out/"calls").glob("*.json"))
    save(out/"usage.json", dict(distinct_responses=len(files),tokens=sum(read(p)["tokens"] for p in files)))
    if api:
        print("Distinct response tokens:", read(out/"usage.json")["tokens"])
    else:
        print("Offline fixture only. No performance scores retained.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api", action="store_true")
    parser.add_argument("--seed", type=int, default=20270117)
    parser.add_argument("--count", type=int, choices=[12, 60, 120], default=12)
    args = parser.parse_args()
    data = list(cases(args.seed, args.count))
    assert len(data)==2*sum(c["equivalent"] for c in data)
    assert all(c["equivalent"] or c["pair"][0]!=c["pair"][1] for c in data)
    src = REPO / "src"
    manifest = dict(base=BASE, model=MODEL, seed=args.seed, count=args.count,
                    inputs=digest(data), script=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                    current=digest([(p.relative_to(src).as_posix(), hashlib.sha256(p.read_bytes()).hexdigest())
                                    for p in sorted((src/"mandol").rglob("*.py"))]))
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        out = ROOT/"results"/"final_eval"/digest(manifest)[:16] if args.api else tmp/"offline"
        (out/"calls").mkdir(parents=True, exist_ok=True)
        save(out/"manifest.json", manifest)
        save(out/"cases.json", data)
        print("Output:", out, flush=True)
        archive = tmp/"base.zip"
        subprocess.run(["git","-C",str(REPO),"archive","--format=zip",f"--output={archive}",BASE,"src"],check=True)
        with zipfile.ZipFile(archive) as z:
            z.extractall(tmp)
        env = os.environ.copy()
        if args.api:
            key = env.get("DASHSCOPE_API_KEY") or getpass.getpass("DashScope API key: ").strip()
            if not key:
                raise SystemExit("Missing API key")
            env["DASHSCOPE_API_KEY"] = key
        for base, path in [(True,tmp/"src"),(False,src)]:
            subprocess.run([sys.executable,"-I","-X","utf8",str(Path(__file__).resolve()),"_worker",
                            str(path),str(out),str(int(base)),str(int(args.api))],env=env,check=True)
        summarize(out, data, args.api)


if __name__ == "__main__":
    if sys.argv[1:2] == ["_worker"]:
        worker(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4]=="1", sys.argv[5]=="1")
    else:
        main()
