"""Run a repeatable cache trace without network access or permanent data."""
from pathlib import Path
from tempfile import TemporaryDirectory
import logging

from mandol.auto_builder.hierarchical_builder import (
    HierarchicalAutoBuilder, HierarchicalBuilderConfig, L1ExtractionResult,
)


def run(policy, path):
    config = HierarchicalBuilderConfig(
        dedup_strategy="adaptive_hybrid", merge_space_chars=100,
        merge_scope_id="demo", merge_cache_db=str(path),
        merge_cache_policy=policy, merge_cache_summary_chars=20,
        merge_api_key="unused", merge_model="offline", merge_max_model_calls=0,
        merge_base_url="https://example.invalid",
    )
    builder = HierarchicalAutoBuilder(config=config)
    for i in range(10):
        text = f"模块{i}完成部署。监控已开启，负责人确认发布流程正常。决定将请求超时设置为{i+1}秒。"
        r = L1ExtractionResult("demo-session","knowledge",text,str(i),[f"source-{i}"])
        merged = builder.merge_l1_result([r])
        assert merged.audit["after_chars"] <= config.merge_space_chars
    # Reopen the database before reading to verify persistence.
    builder = HierarchicalAutoBuilder(config=config)
    summary = builder.archive_l2("demo-session",query="超时",budget=128)
    assert summary and len(summary.content)<=128
    print(policy,summary.content)
    hits = fills = 0
    trace = [0,0,0,1,2,0,3,0,4,0,5,0,6,0,7,0,8,0,9,0]
    for uid in trace:
        access = builder.access_memory("demo-session",str(uid))
        assert access["record"].unit_uid == str(uid) and access["after_chars"] <= 100
        hits += access["layer"]=="L1"
        fills += access["promoted"]
    print(policy,"requests",len(trace),"hits",hits,"fills",fills)


if __name__ == "__main__":
    logging.disable(logging.INFO)
    with TemporaryDirectory() as folder:
        for policy in ("lru","lfu"):
            run(policy,Path(folder)/(policy+".db"))
