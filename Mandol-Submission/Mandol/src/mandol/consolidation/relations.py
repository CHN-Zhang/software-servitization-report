"""Pairwise, non-destructive planning over Mandol's evidence-backed facts."""
from dataclasses import dataclass, replace
from enum import Enum
from types import MappingProxyType
from typing import Mapping, Protocol

from ..auto_builder.fact_relation_v1 import FactRecord as MemoryRecord, Relation, judge_relation


class MemoryRelation(str, Enum):
    DUPLICATE = "duplicate"
    COMPLEMENT = "complement"
    UPDATE = "update"
    CONFLICT = "conflict"
    INDEPENDENT = "independent"
    UNKNOWN = "unknown"


_MAP = {
    Relation.EQUIVALENT: MemoryRelation.DUPLICATE,
    Relation.COMPLEMENTARY: MemoryRelation.COMPLEMENT,
    Relation.SUPERSEDES: MemoryRelation.UPDATE,
    Relation.CONTRADICTS: MemoryRelation.CONFLICT,
    Relation.UNRELATED: MemoryRelation.INDEPENDENT,
    Relation.UNKNOWN: MemoryRelation.UNKNOWN,
}
_ACTIONS = {
    MemoryRelation.DUPLICATE: "merge",
    MemoryRelation.COMPLEMENT: "link",
    MemoryRelation.UPDATE: "version",
    MemoryRelation.CONFLICT: "flag",
    MemoryRelation.INDEPENDENT: "keep",
    MemoryRelation.UNKNOWN: "abstain",
}
_STORED = {value: key for key, value in _MAP.items()}


def storage_decision(a, b, sources):
    """Keep v1 graph relation names and directional IDs stable."""
    from ..auto_builder.fact_relation_v1 import RelationDecision as StoredDecision
    d = plan_pair(a, b, sources).decision
    return StoredDecision(_STORED[d.relation], d.newer_fact_id, d.older_fact_id, d.reason)


@dataclass(frozen=True)
class RelationDecision:
    relation: MemoryRelation
    reason: str
    newer_fact_id: str | None = None
    older_fact_id: str | None = None


@dataclass(frozen=True)
class ConsolidationPlan:
    decision: RelationDecision
    action: str
    records: tuple[MemoryRecord, ...]


class RelationStrategy(Protocol):
    def classify(self, a: MemoryRecord, b: MemoryRecord,
                 source_texts: Mapping[str, str]) -> RelationDecision: ...


class RuleStrategy:
    def classify(self, a, b, source_texts):
        if any(not key.strip() or key.strip().lower() == "unknown"
               for f in (a, b) for key in (f.scope_id, f.subject_id, f.fact_id)):
            return RelationDecision(MemoryRelation.UNKNOWN, "missing identity")
        if a.replaces_fact_id == b.fact_id and b.replaces_fact_id == a.fact_id:
            return RelationDecision(MemoryRelation.UNKNOWN, "cyclic replacement")
        result = judge_relation(a, b, source_texts)
        if result.relation is Relation.EQUIVALENT and a.event_id != b.event_id:
            return RelationDecision(MemoryRelation.UNKNOWN, "different event bindings")
        return RelationDecision(_MAP[result.relation], result.reason,
                                result.newer_fact_id, result.older_fact_id)


def plan_pair(a: MemoryRecord, b: MemoryRecord, source_texts: Mapping[str, str],
              strategy: RelationStrategy | None = None) -> ConsolidationPlan:
    """A plugin can veto a rule decision. Never expose unrelated sources to it.

    Merged records form a read projection only. Original IDs remain in the
    graph for version links and evidence replay.
    """
    sources = MappingProxyType({ref.source_uid: source_texts[ref.source_uid]
                                for f in (a, b) for ref in f.evidence_refs
                                if ref.source_uid in source_texts})
    decision = RuleStrategy().classify(a, b, sources)
    if strategy is not None and decision.relation not in (
            MemoryRelation.UNKNOWN, MemoryRelation.INDEPENDENT):
        try:
            proposed = strategy.classify(a, b, sources)
            if (isinstance(proposed, RelationDecision)
                    and proposed.relation is decision.relation
                    and proposed.newer_fact_id == decision.newer_fact_id
                    and proposed.older_fact_id == decision.older_fact_id
                    and isinstance(proposed.reason, str) and proposed.reason.strip()):
                decision = proposed
            else:
                decision = RelationDecision(MemoryRelation.UNKNOWN, "unconfirmed decision")
        except Exception as exc:
            decision = RelationDecision(MemoryRelation.UNKNOWN, type(exc).__name__)
    records = (a, b)
    if decision.relation is MemoryRelation.DUPLICATE:
        first, second = sorted(records, key=lambda f: f.fact_id)
        refs = tuple(dict.fromkeys(first.evidence_refs + second.evidence_refs))
        records = (replace(first, evidence_refs=refs),)
    return ConsolidationPlan(decision, _ACTIONS[decision.relation], records)
