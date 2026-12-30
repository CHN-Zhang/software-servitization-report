import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from mandol.auto_builder import (HierarchicalAutoBuilder, HierarchicalBuilderConfig,
                                 OrchestratorConfig, MemoryOrchestrator, HighLevelMemoryBuildConfig)
from mandol.auto_builder.local_qwen import LocalQwen


def paths(folder):
    binary, model = folder / "llama-completion.exe", folder / "test.gguf"
    binary.touch()
    model.touch()
    return dict(fact_local_weights=str(model), fact_local_executable=str(binary))


def make(folder, stages=("l1","merge","l2"), **options):
    return HierarchicalAutoBuilder(llm_client=Mock(), config=HierarchicalBuilderConfig(
        fact_db=str(folder / "test.db"), fact_mode="model", merge_scope_id="project",
        fact_as_of="2026-12-25", fact_l2_insights=True, fact_local_stages=stages,
        llm_max_retries=1, **paths(folder), **options))


def response(text):
    return SimpleNamespace(returncode=0, stdout=(text+" [end of text]").encode())


@pytest.mark.parametrize("verdict,expected", [('{"equivalent":true}',1), ('{"equivalent":false}',0),
                                               ('{"equivalent":1}',0),('bad',0)])
def test_offline_all_stages(tmp_path,verdict,expected):
    b = make(tmp_path)
    raw = [SimpleNamespace(uid=str(i),raw_data={"text_content":"2026-12-01 订单服务生产环境TTL为10分钟"})
           for i in range(2)]
    fact = response(json.dumps({"facts":[dict(subject="订单服务",environment="生产环境",attribute="TTL",
                                            value="10分钟",status="asserted",day="2026-12-01")]}))
    with patch("mandol.auto_builder.local_qwen.subprocess.run",
               side_effect=[fact,fact,response(verdict),response('{"insights":[]}')]):
        out = b.run_full_pipeline(raw,session_date="2026-12-01",add_to_system=False)
    assert out["success"], out["errors"]
    assert out["merge_audit"]["merged_count"] == expected
    assert b.local_model.calls == {"l1":2,"merge":1,"l2":1}
    b.llm_client.generate_answer.assert_not_called()


def test_independent_routing_and_no_fallback(tmp_path):
    b = make(tmp_path,("l2",))
    assert b.stage_client("l1") is b.llm_client
    assert b.stage_client("merge") is b.llm_client
    with patch("mandol.auto_builder.local_qwen.subprocess.run",side_effect=OSError):
        assert b._call_llm_with_retry("test",context_id="l2_test") is None
    b.llm_client.generate_answer.assert_not_called()
    with pytest.raises(ValueError):
        make(tmp_path,("merge",),dedup_strategy="cloud_llm")


def test_config_and_no_remote_clients(tmp_path):
    options = {"hierarchical_"+k:v for k,v in paths(tmp_path).items()}
    options["hierarchical_fact_local_stages"] = ("l1","merge","l2")
    config = OrchestratorConfig(enable_episodic=False,enable_entity_relation=False, **options)
    orchestrator = MemoryOrchestrator(None,{},config)
    orchestrator._select_strategy_llms("default",orchestrator._resolve_strategy("default")[1])
    assert isinstance(orchestrator.extraction_llm, LocalQwen)
    cfg = HierarchicalBuilderConfig.from_pipeline(HighLevelMemoryBuildConfig(**options))
    assert cfg.fact_local_stages == ("l1","merge","l2")
    with pytest.raises(ValueError):
        HierarchicalBuilderConfig(fact_local_stages=("bad",))



def test_env_prefix_and_legacy_summary_merge(tmp_path):
    from mandol.auto_builder.atomic_memory import observation
    from mandol.auto_builder import L1ExtractionResult
    text = "2026-12-01 订单服务生产环境TTL为10分钟"
    fact = observation(dict(subject="订单服务", environment="生产环境", attribute="生产环境TTL",
                            value="10分钟", day="2026-12-01", status="asserted"), text, "model", None)
    assert (fact["environment"], fact["attribute"]) == ("prod", "ttl")
    b = make(tmp_path, ("merge",), dedup_strategy="local_llm",
             merge_source_bindings={uid: {"scope_id": "project", "subject_id": "orders", "event_id": "a"}
                                    for uid in ("1", "2")})
    rows = [L1ExtractionResult("s","knowledge",text,uid,[uid]) for uid in ("1", "2")]
    with patch("mandol.auto_builder.local_qwen.subprocess.run",
               return_value=response('{"equivalent":true}')) as call:
        merged = b.merge_l1_result(rows)
    call.assert_called_once()
    assert merged.audit["merged_count"] == 1
