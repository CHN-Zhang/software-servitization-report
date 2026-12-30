from dataclasses import replace

import pytest

from mandol.auto_builder.fact_relation_v1 import EvidenceRef, FactRecord
from mandol.consolidation.versions import QueryContext, QueryMode, VersionManager


SOURCES = {"a": "30", "b": "15", "c": "10"}
QUERY = QueryContext("team", "api", "config_value", "ttl")


def fact(uid, day, previous=None):
    text = SOURCES[uid]
    ref = EvidenceRef.locate(uid, text, text, source_level="L0")
    return FactRecord(uid, "team", "api", "config_value", text, "positive", "asserted",
                      day, None, "day" if day else "unknown", day, None, None, None,
                      (ref,), "rule", "verified", previous, "ttl")


A = fact("a", "2026-10-01")
B = fact("b", "2026-10-05", "a")
C = fact("c", "2026-10-08", "b")


@pytest.mark.parametrize("day, result", [
    ("2026-09-30", ()), ("2026-10-04", (A,)), ("2026-10-05", (B,)), ("2026-10-08", (C,)),
])
def test_effective_day_and_current(day, result):
    manager = VersionManager([C, A, B], SOURCES)
    query = replace(QUERY, mode=QueryMode.AS_OF, as_of=day)
    assert manager.query(query).facts == result
    assert manager.query(QUERY, today=day) == manager.query(query)


def test_history_unknown_and_expiry():
    unknown = fact("c", None)
    end = replace(B, valid_to="2026-10-09")
    manager = VersionManager([end, unknown, A], SOURCES)
    assert not manager.query(QUERY, today="2026-10-09").facts
    result = manager.query(replace(QUERY, mode="history"))
    assert result.facts == (A, end, unknown)
    assert result.source_uids == ("a", "b", "c")


def test_exact_scope_and_competing_values():
    manager = VersionManager([A, replace(B, replaces_fact_id=None), replace(C, condition="test",
                              replaces_fact_id=None)], SOURCES)
    assert manager.query(QUERY, today="2026-11-01").source_uids == ("a", "b")
    for key in ("scope_id", "subject_id", "attribute_key", "condition", "exception"):
        assert not manager.query(replace(QUERY, **{key: "other"})).facts


def test_repeated_observation_is_also_superseded():
    manager = VersionManager([A, replace(A, fact_id="alias"), B], SOURCES)
    assert manager.query(QUERY, today="2026-10-06").facts == (B,)


def test_reject_cycles_dangling_links_and_stale_sources():
    for records in ([replace(A, replaces_fact_id="b"), B], [B], [A, A]):
        with pytest.raises(ValueError):
            VersionManager(records, SOURCES)
    with pytest.raises(ValueError):
        VersionManager([A], {"a": "changed"})
    with pytest.raises(ValueError):
        replace(QUERY, mode="as_of", as_of="2026-02-29")
