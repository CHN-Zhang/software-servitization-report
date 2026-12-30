from dataclasses import replace
import json

import pytest

from mandol.auto_builder.fact_relation_v1 import EvidenceRef, FactRecord
from mandol.consolidation.retrieval import MemoryRetriever
from mandol.consolidation.versions import QueryContext, VersionManager


SOURCES = {"a": "青岛", "b": "北京", "c": "青岛"}
CURRENT = QueryContext("team", "user", "residence")
HISTORY = replace(CURRENT, mode="history")


def fact(uid, day, previous=None):
    text = SOURCES[uid]
    ref = EvidenceRef.locate(uid, text, text, source_level="L0")
    return FactRecord(uid, "team", "user", "residence", text, "positive", "asserted",
                      day, None, "day", day, None, None, None, (ref,), "test", "verified", previous)


A = fact("a", "2026-01-01")
B = fact("b", "2026-02-01", "a")
C = fact("c", "2026-01-01")
MANAGER = VersionManager([B, C, A], SOURCES)


def test_group_sources_and_time_filter_before_ranking():
    retrieve = MemoryRetriever(MANAGER).retrieve
    result = retrieve(replace(CURRENT, mode="as_of", as_of="2026-01-15"), query="北京")
    assert result.facts == (A, C)
    assert json.loads(result.text)["sources"] == ["a", "c"]
    assert retrieve(CURRENT, today="2026-02-01", query="青岛").facts == (B,)
    assert not retrieve(replace(CURRENT, scope_id="other")).facts


def test_exact_budget_and_no_partial_line():
    retrieve = MemoryRetriever(MANAGER).retrieve
    full = retrieve(HISTORY, query="北京")
    assert full.facts == (A, C, B)
    assert full.tokens_used == len(full.text.encode()) and full.counter == "utf8_bytes"
    assert retrieve(HISTORY, token_budget=full.tokens_used).text == full.text
    short = retrieve(HISTORY, token_budget=full.tokens_used - 1, query="北京")
    assert short.source_uids == ("b",) and short.omitted_count == 2
    assert not retrieve(HISTORY, token_budget=0).text
    assert not retrieve(HISTORY, token_budget=short.tokens_used - 1).facts


def test_custom_counter_includes_separators_and_can_skip_oversized_groups():
    retrieve = MemoryRetriever(MANAGER, len).retrieve
    result = retrieve(HISTORY)
    assert result.tokens_used == len(result.text) and result.counter == "custom"
    assert retrieve(HISTORY, token_budget=len(result.text.splitlines()[1])).facts == (B,)


@pytest.mark.parametrize("invalid", [-1, True, 1.2])
def test_invalid_limits_and_counts(invalid):
    with pytest.raises(ValueError):
        MemoryRetriever(MANAGER).retrieve(HISTORY, token_budget=invalid)
    with pytest.raises(ValueError):
        MemoryRetriever(MANAGER, lambda text: invalid).retrieve(HISTORY)
