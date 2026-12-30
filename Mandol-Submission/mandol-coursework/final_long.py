"""Paired stress test on a fixed L1 stream. No provider calls unless --api."""
import argparse
import csv
import getpass
import hashlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from final_eval import ROOT, REPO, MODEL, URL, BASE, digest, save, read
import bench_long_v2 as bench


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--api", action="store_true")
    ap.add_argument("--pilot", action="store_true")
    ap.add_argument("--retriever", choices=["bm25","entity"], default="bm25")
    args = ap.parse_args()
    args.seed = 710 if args.pilot else 20270117
    args.blocks, args.stride = (6, 4) if args.pilot else (40, 8)
    args.profiles = ["stable"] if args.pilot else ["stable","shift","scan"]
    args.limits = [4096] if args.pilot else [4096,16384]
    args.top, args.budget, args.ticket_qa = 4, 512, False
    args.modes = list(bench.MODES)
    assert MODEL == bench.p.model and URL == bench.p.url
    scripts = [ROOT/name for name in ["final_long.py","final_eval.py","bench_long.py","bench_long_v2.py",
                                      "long_metrics.py","run_pipeline38.py"]]
    sources = scripts + sorted((REPO/"src"/"mandol").rglob("*.py"))
    fingerprint = digest([(p.relative_to(ROOT.parent).as_posix(),hashlib.sha256(p.read_bytes()).hexdigest())
                          for p in sources])
    cfg = dict(**vars(args), base=BASE, model=MODEL, code=fingerprint)
    out = ROOT/"results"/"final_long"/("api" if args.api else "offline")/digest(cfg)[:16]
    cache = out/"responses"
    cache.mkdir(exist_ok=True,parents=True)
    save(out/"config.json",cfg)
    print("Output:", out, flush=True)
    client = None
    if args.api:
        key = os.getenv("DASHSCOPE_API_KEY") or getpass.getpass("DashScope API key: ").strip()
        if not key:
            raise SystemExit("Missing API key")
        client = bench.p.openai.OpenAI(api_key=key,base_url=URL,max_retries=0,timeout=90)
    reports = []
    for pi,profile in enumerate(args.profiles):
        stream = bench.trace(args.seed,args.blocks,profile)
        save(out/(profile+".json"),stream)
        for ci,cap in enumerate(args.limits):
            offset = (2*pi+ci)%len(args.modes)
            for mode in args.modes[offset:]+args.modes[:offset]:
                folder = out/profile/str(cap)/mode
                folder.mkdir(parents=True,exist_ok=True)
                report = folder/"counts.json"
                if not report.exists():
                    print(profile,cap,mode,flush=True)
                    # Share exact prompt responses only. Each method gets fresh memory state.
                    with tempfile.TemporaryDirectory() as tmp:
                        stats = bench.run(args,stream,mode,cap,cache,Path(tmp),client)
                        stats["db_bytes"] = sum(f.stat().st_size for f in Path(tmp).glob("cache.db*"))
                    (cache/"details.json").replace(folder/"details.json")
                    stats["first_run_uncached"] = stats.pop("new_requests")
                    save(report,dict(profile=profile,**stats))
                reports.append(read(report))
    if client:
        client.close()
    with (out/"scores.csv").open("w",encoding="utf-8-sig",newline="") as f:
        writer = csv.DictWriter(f,fieldnames=list(reports[0]))
        writer.writeheader()
        writer.writerows(reports)
    subprocess.run([sys.executable,"-X","utf8",str(ROOT/"audit_long_v2.py"),str(out)],check=True)
    files = [p for p in cache.glob("*.json") if p.name!="details.json"]
    save(out/"usage.json",dict(distinct_responses=len(files),tokens=sum(read(p)["tokens"] for p in files)))
    if not args.api:
        print("Fixture only; do not report offline accuracy or timings.")


if __name__=="__main__":
    main()
