"""Run real offline Qwen inference at all three levels."""
from argparse import ArgumentParser
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from mandol.auto_builder import HierarchicalAutoBuilder, HierarchicalBuilderConfig, query_insights
from mandol.core.memory_unit import MemoryUnit


def main():
    parser = ArgumentParser()
    parser.add_argument("--binary", default=r"E:\LLMstudy\d4_llm_experiment\runtime\llama.cpp-b11073\llama-completion.exe")
    parser.add_argument("--weights", default=r"E:\LLMstudy\d4_llm_experiment\models\qwen3-4b-instruct-2507\Qwen3-4B-Instruct-2507-Q4_K_M.gguf")
    parser.add_argument("--gpu-layers", type=int, default=99)
    args = parser.parse_args()
    with TemporaryDirectory() as folder:
        builder = HierarchicalAutoBuilder(config=HierarchicalBuilderConfig(
            fact_mode="model", fact_l2_insights=True, merge_scope_id="demo",
            fact_local_stages=("l1", "merge", "l2"), fact_local_weights=args.weights,
            fact_local_executable=args.binary, fact_local_gpu_layers=args.gpu_layers,
            fact_db=str(Path(folder) / "facts.db"), fact_as_of="2026-12-25",
            llm_max_retries=1, l2_temperature=0))
        print(builder.local_model.model_name, flush=True)
        start = perf_counter()
        units = [MemoryUnit(uid=f"source-{i}", raw_data={"text_content": text})
                 for i, text in enumerate([
                     "2026-12-01 订单服务生产环境TTL为30分钟",
                     "2026-12-01 订单服务生产环境TTL为1800秒",
                     "2026-12-20 订单服务生产环境TTL由30分钟调整为600秒，因为内存不足"])]
        atoms = builder.extract_l1_from_l0_units(units, session_id="demo", session_date="2026-12-21")
        print("L1", [a.metadata["observation"] for a in atoms], flush=True)
        merged = builder.merge_l1_result(atoms)
        print("Merge", merged.audit["atomic"], flush=True)
        snapshot = builder.aggregate_l2_from_l1(merged.records)
        data = json.loads(snapshot.content)
        print("L2", data["insight_audit"], data["insights"], flush=True)
        print("Calls", builder.local_model.calls, "seconds", round(perf_counter()-start, 1), flush=True)
        assert all(builder.local_model.calls.values())
        assert merged.audit["merged_count"] == 1
        assert len(data["topics"]) == 1
        for day, expected in [("2026-12-19", "1800s"), ("2026-12-25", "600s")]:
            result = builder.topic_memory.query("订单服务", "ttl", "prod", as_of=day)
            print(day, result["values"])
            assert result["values"] == [expected]
        assert len(data["topics"][0]["history"][0]["evidence"]) == 2
        assert query_insights(snapshot)


if __name__ == "__main__":
    main()
