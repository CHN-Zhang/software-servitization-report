"""Offline protocol demonstration. --model NAME explicitly uses the Mandol provider."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from mandol.auto_builder import HierarchicalAutoBuilder, HierarchicalBuilderConfig, query_insights
from mandol.core.memory_unit import MemoryUnit


class ExampleResponse:
    """Fixed response to show the validation and citation path without an API key."""
    model_name = "offline-fixture"

    def generate_answer(self, **kwargs):
        return json.dumps({"insights": [
            {"kind": "decision", "text": "因内存不足缩短了订单服务的缓存时间。", "refs": ["F1"]},
            {"kind": "trend", "text": "生产环境 TTL 从 30 分钟降到 10 分钟。", "refs": ["F2", "F1"]},
            {"kind": "association", "text": "无依据的关联", "refs": ["F1", "F99"]},
        ]})


def main(client, path):
    builder = HierarchicalAutoBuilder(llm_client=client, config=HierarchicalBuilderConfig(
        fact_mode="rules", fact_db=str(path), merge_scope_id="checkout",
        fact_as_of="2026-12-25", fact_l2_insights=True, l2_temperature=0))
    texts = ["2026-12-01 订单服务生产环境TTL为30分钟",
             "2026-12-20 生产环境订单服务TTL由30分钟调整为600秒，因为内存不足",
             "2026-12-23 计划订单服务生产环境TTL改为5分钟"]
    units = [MemoryUnit(uid=f"raw-{i}", raw_data={"text_content": t}) for i,t in enumerate(texts)]
    out = builder.run_full_pipeline(units, session_date="2026-12-23", add_to_system=False)
    if not out["success"]:
        raise RuntimeError(out["errors"])
    snapshot = out["l2_result"]
    data = json.loads(snapshot.content)
    print("当前有效值", data["topics"][0]["values"])
    print("模型调用与校验", data["insight_audit"])
    for item in query_insights(snapshot):
        print(item["kind"], item["text"])
        for support in item["support"]:
            for ref in support["fact"]["evidence"]:
                print("  ", ref["source_uid"], ref["quote"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", help="Configured Mandol model name (may call a remote API)")
    options = parser.parse_args()
    if options.model:
        from mandol.llm.llm_client import LLMClient
        client = LLMClient(model_name=options.model)
    else:
        print("离线示例使用固定模型响应，仅验证调用流程和引用。")
        client = ExampleResponse()
    with TemporaryDirectory() as directory:
        main(client, Path(directory) / "demo.db")

