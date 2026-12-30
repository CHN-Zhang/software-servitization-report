from dataclasses import replace
from unittest.mock import Mock

import pytest

from mandol.auto_builder.fact_relation_v1 import EvidenceRef
from mandol.consolidation.relations import MemoryRecord, MemoryRelation, RelationDecision, plan_pair


SOURCES = {"a": "ttl 10", "b": "ttl 10", "c": "ttl 20", "d": "pool 20"}


def fact(uid, **changes):
    key, value = SOURCES[uid].split()
    ref = EvidenceRef.locate(uid, SOURCES[uid], SOURCES[uid], source_level="L0")
    return replace(MemoryRecord(
        uid, "tenant", "server", "config_value", value, "positive", "asserted",
        "2026-01-01", "2026-02-01", "day", "2026-01-01", "prod", None, "release",
        (ref,), "v1", "verified", attribute_key=key), **changes)


@pytest.mark.parametrize("other,relation,action", [
    (fact("b"), "duplicate", "merge"),
    (fact("d"), "complement", "link"),
    (fact("c", valid_from="2026-01-05", observed_at="2026-01-05",
          replaces_fact_id="a"), "update", "version"),
    (fact("c"), "conflict", "flag"),
    (fact("b", subject_id="other"), "independent", "keep"),
    (fact("b", condition="test"), "unknown", "abstain"),
])
def test_pair(other, relation, action):
    a = fact("a")
    plan = plan_pair(a, other, SOURCES)
    assert plan.decision.relation.value == relation
    assert plan.action == action
    assert plan_pair(other, a, SOURCES).decision == plan.decision
    if action == "merge":
        assert len(plan.records) == 1
        assert plan.records[0].evidence_refs == a.evidence_refs + other.evidence_refs
        assert len(a.evidence_refs) == 1
    else:
        assert plan.records == (a, other)
    if action == "version":
        assert plan.decision.newer_fact_id == other.fact_id


@pytest.mark.parametrize("reply", [
    None, TimeoutError(), RelationDecision(MemoryRelation.DUPLICATE, "wrong"),
    RelationDecision(MemoryRelation.UPDATE, "wrong", "c", "a"),
])
def test_invalid_plugin(reply):
    strategy = Mock()
    strategy.classify.side_effect = [reply]
    plan = plan_pair(fact("a"), fact("c"), SOURCES, strategy)
    assert plan.action == "abstain"
    assert len(plan.records) == 2
    assert set(strategy.classify.call_args.args[2]) == {"a", "c"}


def test_boundary():
    strategy = Mock()
    a, b = fact("a"), fact("b")
    for other in (replace(b, scope_id="unknown"), replace(b, scope_id="another"),
                  replace(b, event_id="other"), a):
        assert len(plan_pair(a, other, SOURCES, strategy).records) == 2
    assert plan_pair(a, b, {"a": "edited"}, strategy).action == "abstain"
    assert plan_pair(replace(a, replaces_fact_id="b"), replace(b, replaces_fact_id="a"),
                     SOURCES, strategy).action == "abstain"
    strategy.classify.assert_not_called()
