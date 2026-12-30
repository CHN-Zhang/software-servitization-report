"""Offline regression tests for the L1 strategy boundary and model protocol."""
import json
from threading import Lock
from unittest.mock import Mock

import pytest

from mandol.auto_builder import (
    HierarchicalAutoBuilder, HierarchicalBuilderConfig, HighLevelMemoryBuildConfig,
    L1ExtractionResult, OrchestratorConfig,
)
from mandol.auto_builder.l1_merge_contracts import STRATEGIES as names
from mandol.auto_builder.l1_merge_strategies import STRATEGIES


def make_builder(mode="traditional", **options):
    config = HierarchicalBuilderConfig(
        dedup_strategy=mode, merge_scope_id="scope", merge_similarity_threshold=0,
        merge_source_bindings={
            uid: {"scope_id": "scope", "subject_id": "person", "event_id": "event"}
            for uid in "abc"
        }, **options,
    )
    return HierarchicalAutoBuilder(config=config)


def entry(uid, text="Same event", **metadata):
    return L1ExtractionResult("session", "knowledge", text, uid, [uid], metadata)


def test_every_builtin_has_an_implementation():
    assert set(names) == set(STRATEGIES) | {"custom"}


def test_merge_group_keeps_direct_references_and_counts_once():
    builder = make_builder()
    records = [entry("a", "same"), entry("b", "same!"), entry("c", "same!!")]
    for _ in range(2):
        result = builder.merge_l1(records)
        assert [r.unit_uid for r in result] == ["c"]
        assert result[0].source_unit_uids == ["a", "b", "c"]
        assert dict(builder.last_merge_audit["uid_map"]) == dict.fromkeys("abc", "c")
    assert builder._build_stats["dedup_merged"] == 2
    assert records[2].source_unit_uids == ["c"]


def test_missing_date_cannot_bridge_conflicting_dates():
    builder = make_builder()
    result = builder.merge_l1([entry("a"), entry("b", date="2025"), entry("c", date="2026")])
    assert len(result) == 2
    assert all(not {"b", "c"}.issubset(r.source_unit_uids) for r in result)


@pytest.mark.parametrize("mode", ["safe_v1", "traditional"])
def test_bound_ranges_checked_before_merge(mode):
    builder = make_builder(mode)
    builder.config.merge_source_bindings["a"]["range"] = [1, 3]
    builder.config.merge_source_bindings["b"]["range"] = [2, 4]
    assert len(builder.merge_l1([entry("a"), entry("b")])) == 2


def test_numbers_adjacent_to_chinese_text():
    builder = make_builder()
    assert len(builder.merge_l1([entry("a", "会议在2024年"), entry("b", "会议在2025年")])) == 2


@pytest.mark.parametrize("mode", ["cloud_llm", "local_llm"])
@pytest.mark.parametrize("reply", ['{"equivalent":true}', '{"equivalent":false}', "invalid"])
def test_model_transport_and_fail_closed(monkeypatch, mode, reply):
    import httpx
    import openai
    calls = []
    def respond(request):
        calls.append(request)
        return httpx.Response(200, json={
            "id": "fixture", "created": 1, "model": "fixture", "object": "chat.completion",
            "choices": [{"message": {"role": "assistant", "content": reply},
                         "finish_reason": "stop", "index": 0}],
        })
    client = openai.OpenAI
    monkeypatch.setattr(openai, "OpenAI", lambda **kw: client(
        http_client=httpx.Client(transport=httpx.MockTransport(respond)), **kw))
    key = "test-secret" if mode == "cloud_llm" else None
    builder = make_builder(mode, merge_api_key=key, merge_base_url="http://127.0.0.1:8000/v1",
                           merge_model="fixture", merge_max_model_calls=1)
    result = builder.merge_l1([entry("a"), entry("b"), entry("c")], "extra prompt")
    assert len(calls) == 1
    assert calls[0].url.path == "/v1/chat/completions"
    assert calls[0].headers["authorization"] == "Bearer " + (key or "local")
    assert "extra prompt" in json.loads(calls[0].content)["messages"][0]["content"]
    assert len(result) == (2 if reply == '{"equivalent":true}' else 3)
    assert "MODEL_BUDGET_EXCEEDED" in builder.last_merge_audit["errors"]
    assert ("MODEL_ERROR" in builder.last_merge_audit["errors"]) == (reply == "invalid")


@pytest.mark.parametrize("factory", [HighLevelMemoryBuildConfig, OrchestratorConfig])
def test_upper_config_checks_model_and_limits(factory):
    with pytest.raises(ValueError):
        factory(hierarchical_dedup_strategy="cloud_llm")
    with pytest.raises(ValueError):
        factory(hierarchical_merge_max_model_calls=-1)


def test_checkpoint_omits_secrets_and_custom_object():
    class Plugin:
        name = "custom-demo"
        version = "v1"
        def __init__(self):
            self.lock = Lock()

        def merge(self, builder, records, custom_prompt=None):
            records[0].content = "changed"
            return records

    plugin = Plugin()
    config = HighLevelMemoryBuildConfig(hierarchical_dedup_strategy="custom",
        hierarchical_merge_api_key="test-secret", hierarchical_merge_custom_strategy=plugin)
    snapshot = config.checkpoint_config()
    assert "test-secret" not in repr(config) + json.dumps(snapshot)
    assert snapshot["hierarchical_merge_custom_strategy"]["version"] == "v1"
    builder = HierarchicalAutoBuilder(config=HierarchicalBuilderConfig.from_pipeline(config))
    records = [entry("a")]
    assert builder.merge_l1(records)[0].content == "changed"
    assert records[0].content == "Same event"
    assert builder.last_merge_audit["strategy"] == "custom"


def test_partial_legacy_answer_keeps_unmentioned_records():
    builder = make_builder("original")
    builder.llm_client = Mock()
    builder.llm_client.generate_answer.return_value = json.dumps({
        "unique_items": [], "merged_items": [{"merged_from": ["a", "b"]}]})
    output = builder.merge_l1([entry("a"), entry("b"), entry("c")])
    assert [row.unit_uid for row in output] == ["a", "c"]
    assert dict(builder.last_merge_audit["uid_map"])["b"] == "a"


def test_orchestrator_only_requests_a_dedup_model_when_needed():
    from mandol.auto_builder import MemoryOrchestrator, STYLE_STRATEGIES

    style = STYLE_STRATEGIES["default"]
    config = OrchestratorConfig(enable_episodic=False, enable_entity_relation=False,
                                hierarchical_dedup_strategy="traditional")
    orchestrator = MemoryOrchestrator(None, {style.extraction_llm_name: Mock()}, config)
    orchestrator._select_strategy_llms("default", style)
    config.hierarchical_dedup_strategy = "original"
    with pytest.raises(ValueError, match="requires LLMs"):
        orchestrator._select_strategy_llms("default", style)


def test_invalid_custom_output_stops_before_aggregation():
    plugin = Mock()
    plugin.merge.return_value = [entry("a"), entry("a")]
    builder = make_builder("custom", merge_custom_strategy=plugin)
    with pytest.raises(ValueError, match="Duplicate output"):
        builder.merge_l1([entry("a"), entry("b")])


def test_chunked_extraction_keeps_date_and_participants():
    from mandol.core.memory_unit import MemoryUnit

    builder = make_builder(enable_chunking=True)
    builder._text_splitter = Mock()
    builder._text_splitter.split_text.return_value = ["first", "second"]
    builder.llm_client = Mock()
    builder.llm_client.generate_answer.return_value = "summary"
    rows = builder._extract_l1_with_chunking(
        "first second", [MemoryUnit("a", {"text_content": "first second"})],
        "session", "2026-12-13", ["Alice"], ["knowledge"], None,
    )
    assert len(rows) == 2
    assert all(row.metadata["session_date"] == "2026-12-13" for row in rows)
    assert all(row.metadata["participants"] == ["Alice"] for row in rows)


def test_registration_and_per_call_result():
    from mandol.auto_builder import (
        MergeResult, list_merge_strategies, register_merge_strategy, unregister_merge_strategy,
    )

    class Plugin:
        name = "test_summary"
        version = "v2"

        def merge_result(self, config, records, custom_prompt=None):
            records[0].metadata["tag"] = custom_prompt
            return MergeResult(records, {"checked": True})

    plugin = Plugin()
    register_merge_strategy(plugin)
    try:
        assert plugin.name in list_merge_strategies()
        with pytest.raises(ValueError):
            register_merge_strategy(plugin)
        for cls in (OrchestratorConfig, HighLevelMemoryBuildConfig):
            config = cls(hierarchical_dedup_strategy=plugin.name)
            builder = HierarchicalAutoBuilder(config=HierarchicalBuilderConfig.from_pipeline(config))
            row = entry("a")
            result = builder.merge_l1_result([row], "first")
            assert result.records[0].metadata["tag"] == "first"
            assert result.audit["checked"] and result.audit["strategy"] == plugin.name
            assert not row.metadata
            builder.merge_l1([row], "second")
            assert result.records[0].metadata["tag"] == "first"
        assert config.checkpoint_config()["hierarchical_merge_custom_strategy"]["version"] == "v2"
    finally:
        unregister_merge_strategy(plugin.name)
    with pytest.raises(ValueError):
        make_builder(plugin.name)
    with pytest.raises(ValueError):
        unregister_merge_strategy("traditional")


@pytest.mark.parametrize("backend", ["local_llm", "cloud_llm"])
def test_hybrid_only_reviews_nonidentical_candidates(monkeypatch, backend):
    from mandol.auto_builder import l1_merge_extended as module
    from contextlib import nullcontext

    judge = Mock(return_value=True)
    monkeypatch.setattr(module, "_model_client", lambda config: nullcontext(object()))
    monkeypatch.setattr(module, "_model_decision", judge)
    builder = make_builder("hybrid", merge_review_backend=backend, merge_model="fixture",
                           merge_base_url="http://localhost/v1",
                           merge_api_key="test-key" if backend == "cloud_llm" else None)
    result = builder.merge_l1_result([entry("a"), entry("b"), entry("c", "same event")])
    assert len(result.records) == 1
    assert result.audit["rule_matches"] == 1
    assert result.audit["model_calls"] == judge.call_count == 2
    judge.side_effect = TimeoutError
    result = builder.merge_l1_result([entry("a"), entry("b", "same event")])
    assert result.audit["errors"] == ["MODEL_ERROR"]
    assert len(result.records) == 2
    assert len(builder.merge_l1([entry("a", date="2025"), entry("b", date="2026")])) == 2
    assert builder.last_merge_audit["model_calls"] == 0


def test_index_matches_exhaustive_search_with_mixed_evidence(monkeypatch):
    from mandol.auto_builder import l1_merge_extended as module
    builder = make_builder()
    bindings = builder.config.merge_source_bindings
    rows = []
    for i in range(120):
        uid = str(i)
        bindings[uid] = dict(scope_id="scope", subject_id=str(i % 17), event_id=str(i % 11))
        rows.append(entry(uid))
    # One pair matches via event; another via a shared source with no event ID.
    rows.append(entry("a"))
    rows.append(entry("b"))
    bindings["c"].pop("event_id")
    rows.extend([entry("c"), L1ExtractionResult("session", "knowledge", "Same event", "d", ["c"])])
    indexed = builder.merge_l1_result(rows)
    monkeypatch.setattr(module, "_candidate_keys", lambda record, config: ("all",))
    exhaustive = builder.merge_l1_result(rows)
    assert indexed.records == exhaustive.records
    assert indexed.audit["uid_map"] == exhaustive.audit["uid_map"]
    assert indexed.audit["comparisons"] == 2
    assert exhaustive.audit["comparisons"] > 7000


def test_hybrid_validates_backend_at_configuration():
    with pytest.raises(ValueError, match="merge_api_key"):
        OrchestratorConfig(hierarchical_dedup_strategy="hybrid",
                           hierarchical_merge_base_url="http://localhost/v1",
                           hierarchical_merge_model="fixture")
    with pytest.raises(ValueError, match="merge_review_backend"):
        make_builder("hybrid", merge_review_backend="unknown")
