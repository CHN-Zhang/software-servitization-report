"""From Mandol, with PYTHONPATH=src, run python -m examples.day2_scale.

Offline synthetic L1 batch benchmark. No extraction, graph persistence, or retrieval.
Each block of ten has one exact repeat and one capitalization variant. Timings cover
only merge_l1_result. JSON byte counts include record metadata but exclude audits.
Hybrid uses zero model calls and explicitly reports budget abstentions.
"""
import argparse
from pathlib import Path
from dataclasses import asdict
import json
from math import ceil
from statistics import median
from time import perf_counter

from mandol.auto_builder import HierarchicalAutoBuilder, HierarchicalBuilderConfig, L1ExtractionResult

MODES = ("none", "safe_v1", "traditional", "hybrid")
SIZES = (100, 500, 1000, 5000, 10000)


def fixture(size):
    records, bindings = [], {}
    for i in range(size):
        event = i - 1 if i % 10 in (1, 3) else i
        text = f"Build {event} passed its release checks."
        source = f"source-{i}"
        bindings[source] = dict(scope_id="demo", subject_id="release", event_id=str(event))
        records.append(L1ExtractionResult(
            f"l1-{i}", "knowledge", text.upper() if i % 10 == 3 else text,
            f"session-{i}", [source], {"extraction_style": "default"},
        ))
    return records, bindings


def jsonl_bytes(rows):
    return sum(len(json.dumps(asdict(r), separators=(",", ":"), ensure_ascii=False).encode()) + 1
               for r in rows)


def benchmark(size, mode, repeats=1):
    if mode not in MODES or size < 1 or repeats < 1:
        raise ValueError("Choose an offline mode and positive size and repeats")
    rows, bindings = fixture(size)
    config = HierarchicalBuilderConfig(
        dedup_strategy=mode, merge_scope_id="demo", merge_source_bindings=bindings,
        merge_max_candidate_groups=size, merge_max_model_calls=0,
        merge_review_backend="local_llm", merge_base_url="http://127.0.0.1:1/v1",
        merge_model="disabled",
    )
    times = []
    for _ in range(repeats):
        builder = HierarchicalAutoBuilder(config=config)
        start = perf_counter()
        result = builder.merge_l1_result(rows)
        times.append((perf_counter() - start) * 1000)
        audit = result.audit
        allowed = {"MODEL_BUDGET_EXCEEDED"} if mode == "hybrid" else set()
        if (audit.get("model_calls") or audit.get("status") == "batch_fallback"
                or set(audit.get("errors", ())) - allowed):
            raise RuntimeError((mode, size, audit.get("errors")))
        if sorted(s for r in result.records for s in r.source_unit_uids) != sorted(bindings):
            raise RuntimeError("Missing or duplicated source IDs")
    return dict(strategy=mode, input_count=size, output_count=len(result.records),
                input_chars=sum(len(r.content) for r in rows),
                output_chars=sum(len(r.content) for r in result.records),
                input_jsonl_bytes=jsonl_bytes(rows), output_jsonl_bytes=jsonl_bytes(result.records),
                comparisons=audit.get("comparisons"), model_calls=audit.get("model_calls", 0),
                audit_errors=audit.get("errors", []), model_budget=0,
                model_budget_skipped_groups=audit.get("model_budget_skipped_groups", 0),
                merge_ms=times, median_ms=median(times),
                p95_ms=sorted(times)[ceil(.95 * repeats) - 1] if repeats >= 20 else None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", nargs="+", type=int, default=SIZES)
    parser.add_argument("--modes", nargs="+", choices=MODES, default=MODES)
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--task", choices=("scale", "relations", "both"), default="both")
    parser.add_argument("--output", type=Path, help="Write clean JSON without framework logs")
    args = parser.parse_args()
    report = {}
    if args.task != "scale":
        if __package__:
            from .relations_day1.evaluate import evaluate
        else:
            from relations_day1.evaluate import evaluate
        report["relations_dev"] = evaluate()
    if args.task != "relations":
        report["scale"] = [benchmark(n, mode, args.repeats)
                           for n in args.sizes for mode in args.modes]
    payload = json.dumps(report, indent=2)
    if args.output:
        args.output.write_text(payload, encoding="utf-8")
    else:
        print(payload)


if __name__ == "__main__":
    main()
