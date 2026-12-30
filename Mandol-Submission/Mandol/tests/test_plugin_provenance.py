from types import SimpleNamespace
import pytest
from mandol.auto_builder import HierarchicalAutoBuilder, HierarchicalBuilderConfig, L1ExtractionResult


class PairPlugin:
    def merge(self, builder, records, custom_prompt=None):
        records[0].source_unit_uids.extend(records[1].source_unit_uids)
        return records[:1]


def run(plugin, other="alice"):
    config = HierarchicalBuilderConfig(
        dedup_strategy="custom", merge_custom_strategy=plugin, merge_scope_id="team",
        merge_source_bindings={key: dict(scope_id="team", subject_id=name, event_id="event")
                               for key, name in [("a", "alice"), ("b", other)]})
    builder = HierarchicalAutoBuilder(config=config)
    rows = [L1ExtractionResult("session", "knowledge", "same", uid, [uid]) for uid in "ab"]
    result = builder.merge_l1_result(rows)
    assert rows[0].source_unit_uids == ["a"]
    return result


def test_legacy_plugin_infers_provenance():
    assert run(PairPlugin()).audit["uid_map"] == [("a", "a"), ("b", "a")]


def test_cross_subject_rejected():
    with pytest.raises(ValueError, match="Incompatible"):
        run(PairPlugin(), "bob")


def test_silent_drop_rejected():
    with pytest.raises(ValueError, match="mapping"):
        run(SimpleNamespace(merge=lambda builder, records, prompt: records[:1]))
