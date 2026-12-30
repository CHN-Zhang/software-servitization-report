"""Offline, reproducible L0 -> L1 -> consolidation -> L2 demonstration."""
from pathlib import Path
from tempfile import TemporaryDirectory

from mandol.auto_builder import HierarchicalAutoBuilder, HierarchicalBuilderConfig
from mandol.core.memory_unit import MemoryUnit


def main(path):
    builder = HierarchicalAutoBuilder(config=HierarchicalBuilderConfig(
        fact_mode="rules", merge_scope_id="checkout", fact_db=str(path), fact_as_of="2026-12-25"))

    def ingest(day, *messages):
        units = [MemoryUnit(uid=f"{day}-{i}", raw_data={"text_content": message})
                 for i, message in enumerate(messages)]
        result = builder.run_full_pipeline(units, session_id=day, session_date=day, add_to_system=False)
        if not result["success"]:
            raise RuntimeError(result["errors"])
        print(day, "L1 保留", len(result["l1_results"]), "合并", result["merge_audit"]["merged_count"])

    ingest("2026-12-01", "2026-12-01 订单服务生产环境缓存过期时间为30分钟。",
           "2026-12-01 生产环境订单服务TTL为1800秒。",
           "2026-12-01 订单服务测试环境TTL为30分钟。")
    ingest("2026-12-20", "2026-12-20 生产环境订单服务TTL由30分钟调整为600秒，因为内存不足。",
           "2026-12-21 计划订单服务生产环境TTL改为5分钟。")
    for day, env, expected in [("2026-12-19", "prod", ["1800s"]),
                               ("2026-12-25", "prod", ["600s"]),
                               ("2026-12-25", "test", ["1800s"])]:
        view = builder.topic_memory.query("订单服务", "ttl", env, as_of=day)
        print(day, env, view["state"], view["values"], "原因", view["current"][0]["reasons"])
        assert view["values"] == expected
    ingest("2026-12-24", "2026-12-20 生产环境订单服务TTL为900秒。")
    view = builder.topic_memory.query("订单服务", "ttl", "prod", as_of="2026-12-25")
    print("未裁决冲突", view["values"], "独立保存的计划", [p["value"] for p in view["pending"]])
    assert view["state"] == "conflict" and view["values"] == ["600s", "900s"]
    assert [p["value"] for p in view["pending"]] == ["300s"]


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        main(Path(folder) / "demo.db")

