import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from mandol.auto_builder import (HierarchicalAutoBuilder, HierarchicalBuilderConfig,
                                 OrchestratorConfig, HighLevelMemoryBuildConfig)


def make(tmp_path, scope="project", mode="rules", **kwargs):
    return HierarchicalAutoBuilder(config=HierarchicalBuilderConfig(
        fact_mode=mode, fact_db=str(tmp_path / "events.db"), merge_scope_id=scope,
        fact_as_of="2026-12-25", **kwargs))


def unit(key, text):
    return SimpleNamespace(uid=key, raw_data={"text_content": text}, metadata={})


def run(b, *units, day="2026-12-21"):
    result = b.run_full_pipeline(list(units), session_id=units[0].uid,
                                 session_date=day, add_to_system=False)
    assert result["success"], result["errors"]
    return result


def read(b, day="2026-12-25", env="prod"):
    return b.topic_memory.query("订单服务", "ttl", env, as_of=day)


OLD = "2026-12-01 订单服务生产环境缓存过期时间为30分钟"
NEW = "2026-12-20 生产环境订单服务TTL由30分钟调整为600秒，因为内存不足"


@pytest.mark.parametrize("reverse", [True, False])
def test_replay_history_scope_and_reopen(tmp_path, reverse):
    b = make(tmp_path)
    sessions = [(unit("1", OLD), "2026-12-01"), (unit("2", NEW), "2026-12-20")]
    for u, day in sessions[::-1] if reverse else sessions:
        run(b, u, day=day)
    b = make(tmp_path)
    assert read(b)["values"] == ["600s"]
    assert read(b)["current"][0]["reasons"] == ["内存不足"]
    assert read(b,"2026-12-19")["values"] == ["1800s"]
    assert read(b,"2026-12-20")["values"] == ["600s"]
    before = read(b)
    run(b, sessions[1][0], day=sessions[1][1])
    assert read(b) == before
    assert len(before["updates"]) == 1
    assert read(make(tmp_path, "other"))["state"] == "unknown"


def test_merge_plan_conflict_and_offsets(tmp_path):
    b = make(tmp_path)
    out = run(b, unit("1", OLD + "。" + OLD),
              unit("2", "2026-12-01 生产环境订单服务TTL为1800秒"),
              unit("3", "2026-12-01 订单服务测试环境TTL为10分钟"),
              unit("4", "2026-12-22 计划订单服务生产环境TTL改为5分钟"))
    assert out["merge_audit"]["merged_count"] == 2
    refs = read(b)["current"][0]["evidence"]
    assert {r["span_start"] for r in refs} == {0, len(OLD)+1}
    assert len(refs) == 3
    assert read(b)["pending"][0]["status"] == "planned"
    assert read(b, env="test")["values"] == ["600s"]
    conflict = run(b, unit("5", "2026-12-01 订单服务生产环境TTL为10分钟"))
    assert read(b)["state"] == "conflict"
    assert len(read(b)["current"]) == 2
    payload = json.loads(conflict["l2_result"].content)
    assert "conflict" in b._build_retrieval_text_from_l2(payload)


def test_no_inferred_effective_day_or_replacement(tmp_path):
    b = make(tmp_path)
    run(b, unit("a", "订单服务生产环境TTL为30分钟"))
    assert read(b)["state"] == "unknown"
    assert len(read(b)["pending"]) == 1
    run(b, unit("b", OLD), unit("c", "2026-12-22 订单服务生产环境TTL为10分钟"))
    assert read(b)["state"] == "conflict"
    assert not read(b)["updates"]


def test_rollback_and_tamper(tmp_path):
    b = make(tmp_path)
    run(b, unit("a", OLD))
    rows = b.extract_l1_from_l0_units([unit("b", NEW), unit("a", NEW)], session_date="2026-12-21")
    with pytest.raises(ValueError, match="reused"):
        b.aggregate_l2_from_l1(rows)
    assert len(read(b)["history"]) == 1
    rows[0].metadata["evidence"][0]["quote"] = "wrong"
    with pytest.raises(ValueError, match="evidence"):
        b.merge_l1_result(rows)


def test_model_rejects_missing_evidence_and_bad_json(tmp_path):
    b = make(tmp_path, mode="model")
    item = dict(subject="订单服务", environment="生产环境", attribute="缓存过期时间",
                value="30分钟", day="2026-12-01", status="asserted")
    b.llm_client = Mock()
    b.llm_client.generate_answer.side_effect = [
        json.dumps({"facts":[item, dict(item, value="5分钟")]}), "bad json"]
    result = run(b, unit("a", OLD), unit("b", "临时讨论"))
    assert result["merge_audit"]["atomic"]["unresolved"] == 2
    assert read(b)["values"] == ["1800s"]


def test_summary_lane_and_public_options(tmp_path):
    b = make(tmp_path, fact_keep_summaries=True)
    b.llm_client = Mock()
    b.llm_client.generate_answer.return_value = "narrative"
    out = run(b, unit("u", OLD))
    assert json.loads(out["l2_result"].content)["narrative_summary"] == "narrative"
    assert len(out["l1_results"]) == 3
    for cls in (OrchestratorConfig, HighLevelMemoryBuildConfig):
        cfg = cls(hierarchical_fact_mode="rules", hierarchical_merge_scope_id="project",
                  hierarchical_fact_db=str(tmp_path / "facts.db"))
        assert HierarchicalBuilderConfig.from_pipeline(cfg).fact_mode == "rules"

    
def test_simultaneous_changes_and_later_ambiguous_update(tmp_path):
    b = make(tmp_path)
    run(b, unit("base", OLD))
    result = run(b, unit("a", NEW), unit("b", "2026-12-20 订单服务生产环境TTL改为15分钟"))
    assert result["merge_audit"]["atomic"]["conflicts"][0]["values"] == ["600s", "900s"]
    assert read(b)["values"] == ["600s", "900s"]
    assert len(read(b)["updates"]) == 2
    run(b, unit("c", "2026-12-23 订单服务生产环境TTL改为20分钟"))
    assert read(b)["state"] == "conflict"
    assert read(b)["history"][-1]["unresolved_update"]


def test_model_cannot_drop_environment_or_shorten_number(tmp_path):
    b = make(tmp_path, mode="model")
    item = dict(subject="订单服务", attribute="缓存过期时间", value="30分钟",
                day="2026-12-01", status="asserted")
    b.llm_client = Mock()
    b.llm_client.generate_answer.return_value = json.dumps({"facts": [
        item, dict(item, environment="生产环境", value="0分钟")]})
    result = run(b, unit("a", OLD))
    assert result["merge_audit"]["atomic"]["unresolved"] == 1
    assert read(b)["state"] == read(b, env=None)["state"] == "unknown"


def test_hybrid_offline_and_scope_guard(tmp_path):
    b = make(tmp_path, mode="hybrid")
    b.llm_client = Mock()
    result = run(b, unit("u", "2026-12-01 prod orders ttl = 10 min"))
    b.llm_client.generate_answer.assert_not_called()
    assert b.topic_memory.query("orders", "ttl", "prod", as_of="2026-12-01")["values"] == ["600s"]
    with pytest.raises(ValueError, match="scope"):
        make(tmp_path, "wrong").merge_l1_result(result["l1_results"])


def test_future_and_unverified_observation_time(tmp_path):
    b = make(tmp_path)
    run(b, unit("a", OLD), day=None)
    run(b, unit("b", NEW))
    assert not read(b)["updates"]
    assert read(b)["state"] == "conflict"
    assert read(b, day="2026-11-01")["state"] == "unknown"
