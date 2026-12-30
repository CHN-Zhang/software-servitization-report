import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from mandol.auto_builder import (HierarchicalAutoBuilder, HierarchicalBuilderConfig,
                                 HighLevelMemoryBuildConfig, OrchestratorConfig, query_insights)
from mandol.auto_builder.l2_insights import PROMPT


OLD = "2026-12-01 订单服务生产环境TTL为30分钟"
NEW = "2026-12-20 生产环境订单服务TTL由30分钟调整为600秒，因为内存不足"


def build(tmp_path, scope="project", **opts):
    client = Mock(model_name="offline-test")
    client.generate_answer.return_value = '{"insights":[]}'
    return HierarchicalAutoBuilder(llm_client=client, config=HierarchicalBuilderConfig(
        fact_db=str(tmp_path / "test.db"), merge_scope_id=scope, fact_mode="rules",
        fact_l2_insights=True, fact_as_of="2026-12-25", llm_max_retries=1, **opts))


def run(builder, session, *texts):
    units = [SimpleNamespace(uid=f"{session}-{i}", raw_data={"text_content": t}) for i,t in enumerate(texts)]
    out = builder.run_full_pipeline(units, session_id=session, session_date="2026-12-21", add_to_system=False)
    assert out["success"], out["errors"]
    return out["l2_result"]


def output(*items):
    return json.dumps({"insights": [dict(kind=k, text=t, refs=r) for k,t,r in items]})


def test_versions_evidence_replay_and_search(tmp_path):
    b = build(tmp_path)
    run(b, "a", OLD)
    b.llm_client.generate_answer.return_value = output(
        ("decision", "因为内存不足缩短过期时间", ["F1"]),
        ("trend", "过期时间由30分钟降至10分钟", ["F1","F2"]),
        ("decision", "无效的引用", ["F25"]),
        ("trend", "没有引用前一版本", ["F1"]),
        ("conflict", "历史值并非冲突", ["F1","F2"]))
    snapshot = run(b, "b", NEW)
    data = json.loads(snapshot.content)
    assert data["insight_audit"]["rejected"] == 3
    assert len(query_insights(data)) == 2
    trend, = query_insights(snapshot, subject="订单服务", kind="trend")
    assert trend["status"] == "model_inference"
    assert [s["fact"]["evidence"][0]["quote"] for s in trend["support"]] == [NEW, OLD]
    assert trend["text"] not in b._build_retrieval_text_from_l2(data)
    assert query_insights(snapshot, subject="支付服务") == []
    assert run(b,"b",NEW).content == snapshot.content
    assert b.llm_client.generate_answer.call_count == 3  # partial responses are never cached


def test_cache_separation_and_invalidation(tmp_path):
    b = build(tmp_path)
    b.llm_client.generate_answer.return_value = output(("decision","内存不足",["F1"]))
    first = run(b,"a",NEW)
    second = build(tmp_path)
    assert run(second,"a",NEW).content == first.content
    second.llm_client.generate_answer.assert_not_called()
    run(second,"b",OLD)
    assert second.llm_client.generate_answer.call_count == 1
    other = build(tmp_path, "other")
    run(other,"a",NEW)
    other.llm_client.generate_answer.assert_called_once()


def test_conflict_is_not_resolved_by_model(tmp_path):
    b = build(tmp_path)
    b.llm_client.generate_answer.return_value = output(
        ("conflict","两个来源记录不同",["F1","F2"]), ("decision","强制覆盖",["F1"]))
    snapshot = run(b,"a",OLD,"2026-12-01 订单服务生产环境TTL为5分钟")
    assert [i["kind"] for i in query_insights(snapshot)] == ["conflict"]
    assert b.topic_memory.query("订单服务","ttl","prod",as_of="2026-12-25")["state"] == "conflict"


def test_related_context_and_exclusions(tmp_path):
    b = build(tmp_path, fact_l2_related=4)
    run(b,"a", "2026-12-01 支付服务生产环境TTL为15分钟",
        "2026-12-01 订单服务测试环境TTL为2分钟")
    b.llm_client.generate_answer.return_value = output(("association","两个服务可能共用策略",["F1","F2"]))
    snap = run(b,"b", OLD, "2026-12-22 计划订单服务生产环境TTL改为5分钟",
               "2027-01-01 订单服务生产环境TTL改为9分钟")
    prompt = b.llm_client.generate_answer.call_args.kwargs["prompt"]
    rows = json.loads(prompt[len(PROMPT):])
    assert {r["subject"] for r in rows} == {"订单服务","支付服务"}
    assert {r["environment"] for r in rows} == {"prod"}
    assert {r["value"] for r in rows} == {"1800s","900s"}
    assert len(query_insights(snap, kind="association")) == 1


@pytest.mark.parametrize("bad,status", [(None,"no_client"), ("bad","invalid_response"),
                                         (TimeoutError(),"unavailable"), ('{"insights":[1]}',"rejected")])
def test_degraded_mode(tmp_path,bad,status):
    b = build(tmp_path)
    if bad is None:
        b.llm_client = None
    elif isinstance(bad, Exception):
        b.llm_client.generate_answer.side_effect = bad
    else:
        b.llm_client.generate_answer.return_value = bad
    data = json.loads(run(b,"a",OLD).content)
    assert data["insights"] == [] and data["insight_audit"]["status"] == status
    assert data["topics"][0]["values"] == ["1800s"]


def test_budget_never_splits_conflicts(tmp_path):
    b = build(tmp_path, fact_l2_prompt_chars=1024)
    data = json.loads(run(b,"a",*(f"2026-12-01 订单服务生产环境TTL为{i}分钟" for i in range(10))).content)
    assert data["insight_audit"]["omitted"] == 10
    assert data["insight_audit"]["status"] == "no_evidence"
    b.llm_client.generate_answer.assert_not_called()


def test_no_cross_environment_conclusion(tmp_path):
    b = build(tmp_path)
    b.llm_client.generate_answer.return_value = output(("association","混淆环境",["F1","F2"]))
    assert not query_insights(run(b,"a",OLD,"2026-12-01 支付服务测试环境TTL为2分钟"))


def test_options(tmp_path):
    for cls in (HighLevelMemoryBuildConfig, OrchestratorConfig):
        config = cls(hierarchical_merge_scope_id="scope", hierarchical_fact_db=str(tmp_path / "db"),
                     hierarchical_fact_mode="rules", hierarchical_fact_l2_insights=True,
                     hierarchical_fact_l2_related=3)
        assert HierarchicalBuilderConfig.from_pipeline(config).fact_l2_related == 3
    with pytest.raises(ValueError):
        HierarchicalBuilderConfig(fact_l2_insights=True)

