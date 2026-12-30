from types import SimpleNamespace
from threading import Lock

from mandol.auto_builder.hierarchical_builder import HierarchicalBuilderConfig, L1ExtractionResult
from mandol.auto_builder.l1_merge_extended import GradedMergeStrategy


def test_traditional_merges_paraphrase_and_preserves_sources():
    config = HierarchicalBuilderConfig(dedup_strategy="traditional", merge_scope_id="owner",
        merge_source_bindings={s: {"scope_id": "owner", "subject_id": "person", "event_id": "event"}
                               for s in ("s1", "s2")}, merge_similarity_threshold=.55)
    builder = SimpleNamespace(config=config, _build_stats={"dedup_merged": 0}, _merge_stats_lock=Lock())
    a = L1ExtractionResult("session", "knowledge", "Alice visited Beijing in 2024.", "a", ["s1"], {"session_date": "2024"})
    b = L1ExtractionResult("session", "knowledge", "In 2024, Alice visited Beijing.", "b", ["s2"], {"session_date": "2024"})
    result = GradedMergeStrategy("traditional").merge(builder, [a, b])
    assert len(result) == 1
    assert result[0].source_unit_uids == ["s1", "s2"]
    assert a.source_unit_uids == ["s1"]
    assert builder.last_merge_audit["merged_count"] == 1


def test_conflicting_number_and_date_do_not_merge():
    config = HierarchicalBuilderConfig(dedup_strategy="traditional", merge_scope_id="owner",
        merge_source_bindings={s: {"scope_id": "owner", "subject_id": "person", "event_id": "event"}
                               for s in ("s1", "s2")}, merge_similarity_threshold=0)
    builder = SimpleNamespace(config=config, _build_stats={"dedup_merged": 0}, _merge_stats_lock=Lock())
    a = L1ExtractionResult("session", "knowledge", "Travel on 2024-01-01", "a", ["s1"], {})
    b = L1ExtractionResult("session", "knowledge", "Travel on 2024-01-02", "b", ["s2"], {})
    assert len(GradedMergeStrategy("traditional").merge(builder, [a, b])) == 2

def test_hybrid_dated_settings_and_guards(monkeypatch):
    from mandol.auto_builder import l1_merge_extended as ext
    calls = []
    def review(self, a, b):
        calls.append((a.content, b.content))
        return False
    monkeypatch.setattr(ext._BatchJudge, "accepts", review)
    config = HierarchicalBuilderConfig(dedup_strategy="hybrid", merge_scope_id="owner",
        merge_base_url="https://example.invalid", merge_model="mock", merge_api_key="mock",
        merge_source_bindings={uid: dict(scope_id="owner", subject_id="db", event_id="release")
                               for uid in ("x", "y")})
    def run(a, b):
        items = [L1ExtractionResult("s", "knowledge", text, uid, [uid], {})
                 for text, uid in zip((a, b), ("x", "y"))]
        return GradedMergeStrategy("hybrid").merge_result(config, items)

    key = "2027-01-03 同步服务预发环境队列容量"
    original = key + "为32GB"
    for phrase in ("设置为", "配置为", "当前为", "是", "="):
        result = run(original, key + phrase + "32GB。")
        assert len(result.records) == 1
        assert result.audit["normalized_matches"] == 1
        assert result.records[0].source_unit_uids == ["x", "y"]
    for variant in ("并非32GB", "为32MB", "为33GB", "计划为32GB", "为-32GB"):
        assert len(run(original, key + variant).records) == 2
    for before, after in (("预发", "生产"), ("01-03", "01-04"), ("队列容量", "磁盘容量")):
        assert len(run(original, original.replace(before, after)).records) == 2
    assert not calls
    assert len(run("同步服务已完成灰度发布并通过验收", "同步服务已完成灰度发布且通过验收").records) == 2
    assert len(calls) == 1

