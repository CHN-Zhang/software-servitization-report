"""Read-only, effective-day queries over a verified snapshot of Mandol facts."""
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Iterable, Mapping

from ..auto_builder.fact_relation_v1 import UNKNOWN, EvidenceRef, FactRecord, Relation, judge_relation


class QueryMode(StrEnum):
    CURRENT = "current"
    AS_OF = "as_of"
    HISTORY = "history"


def _day(value: str) -> str:
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError("Expected YYYY-MM-DD")
    return value


@dataclass(frozen=True)
class QueryContext:
    scope_id: str
    subject_id: str
    predicate: str
    attribute_key: str | None = None
    mode: QueryMode = QueryMode.CURRENT
    as_of: str | None = None
    condition: str | None = None
    exception: str | None = None
    modality: str = "asserted"
    event_id: str | None = None

    def __post_init__(self):
        if not self.scope_id or not self.subject_id or UNKNOWN in (self.subject_id, self.scope_id):
            raise ValueError("Known scope and subject required")
        if QueryMode(self.mode) == QueryMode.AS_OF:
            _day(self.as_of)
        elif self.as_of is not None:
            raise ValueError("as_of is only valid for AS_OF queries")


@dataclass(frozen=True)
class RetrievalResult:
    facts: tuple[FactRecord, ...]
    source_uids: tuple[str, ...]


def _key(record):
    return (record.scope_id, record.subject_id, record.predicate, record.attribute_key,
            record.condition, record.exception, record.modality)


def _version(fact):
    # The builder points at one representative of repeated observations.
    return (_key(fact), fact.valid_from, fact.valid_to, fact.event_id, fact.value, fact.polarity)


class VersionManager:
    """Rebuild after writes. Use explicit verified replacement links only.

    Unresolved competing claims remain visible. HISTORY also includes undated
    and scheduled facts. AS_OF refers to effective time, not ingestion time.
    """

    def __init__(self, facts: Iterable[FactRecord], source_texts: Mapping[str, str]):
        records = {}
        self._groups = {}
        self._ends = {}
        for fact in facts:
            if fact.fact_id in records:
                raise ValueError("Duplicate fact ID")
            if fact.extraction_status != "verified" or not all(
                    ref.verify(source_texts) for ref in fact.evidence_refs):
                raise ValueError("Unverified fact or stale source")
            records[fact.fact_id] = fact
            self._groups.setdefault(_key(fact), []).append(fact)
        for fact in records.values():
            if fact.replaces_fact_id is None:
                continue
            old = records.get(fact.replaces_fact_id)
            if old is None:
                raise ValueError("Missing replacement target")
            decision = judge_relation(fact, old, source_texts)
            if decision.relation != Relation.SUPERSEDES or decision.newer_fact_id != fact.fact_id:
                raise ValueError("Invalid replacement link")
            key = _version(old)
            self._ends[key] = min(self._ends.get(key, fact.valid_from), fact.valid_from)

    @classmethod
    def from_graph(cls, graph, scope_id: str):
        from ..auto_builder.fact_memory_v1 import FACT_SPACE, verify_fact_graph

        verify_fact_graph(graph, scope_id)
        facts, texts = [], {}
        for unit in graph.get_units_in_memory_space(FACT_SPACE):
            row = dict(unit.metadata["fact_record"])
            if row["scope_id"] != scope_id:
                continue
            refs = tuple(EvidenceRef(**ref) for ref in row["evidence_refs"])
            row["evidence_refs"] = refs
            facts.append(FactRecord(**row))
            for ref in refs:
                texts[ref.source_uid] = graph.get_unit(ref.source_uid).raw_data["text_content"]
        return cls(facts, texts)

    def query(self, context: QueryContext, *, today: str | None = None) -> RetrievalResult:
        day = context.as_of
        if context.mode == QueryMode.CURRENT:
            day = date.today().isoformat() if today is None else _day(today)
        selected = []
        for fact in self._groups.get(_key(context), ()):
            if context.event_id is not None and fact.event_id != context.event_id:
                continue
            if day is not None:
                end = self._ends.get(_version(fact))
                if (not fact.valid_from or fact.valid_from > day
                        or (fact.valid_to and fact.valid_to <= day) or (end and end <= day)):
                    continue
            selected.append(fact)
        selected.sort(key=lambda f: (f.valid_from is None, f.valid_from or "", f.fact_id))
        sources = dict.fromkeys(ref.source_uid for f in selected for ref in f.evidence_refs)
        return RetrievalResult(tuple(selected), tuple(sources))
