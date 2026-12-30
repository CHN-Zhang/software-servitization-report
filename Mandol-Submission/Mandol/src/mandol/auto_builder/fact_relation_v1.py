"""T07 offline fact relation prototype; no graph writes or LLM extraction.

Callers supply structured facts and original source texts. This module verifies
the evidence span before making a conservative, directional relation judgment.
"""

from dataclasses import dataclass
from datetime import date
from enum import Enum
import hashlib
from typing import Mapping, Optional, Tuple


UNKNOWN = "unknown"
PREDICATES = frozenset({"residence", "employment", "config_value", "plan_event"})
SINGLE_VALUED = frozenset({"residence", "employment", "config_value", "plan_event"})
REPLACEABLE = frozenset({"residence", "employment", "config_value", "plan_event"})


class Relation(str, Enum):
    EQUIVALENT = "EQUIVALENT"
    COMPLEMENTARY = "COMPLEMENTARY"
    SUPERSEDES = "SUPERSEDES"
    CONTRADICTS = "CONTRADICTS"
    UNRELATED = "UNRELATED"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class EvidenceRef:
    source_uid: str
    source_content_hash: str
    span_start: int
    span_end: int
    quote: str
    source_level: str  # L0 original observation or L1 summary; never implicit.

    @classmethod
    def locate(cls, source_uid: str, source_text: str, quote: str, *,
               source_level: str, span_start: Optional[int] = None) -> "EvidenceRef":
        """Locate a quote with Unicode code-point offsets [start, end).

        Repeated quotes require an explicit start; silently choosing an
        occurrence would make evidence provenance ambiguous.
        """
        if not isinstance(source_uid, str) or not source_uid or not isinstance(source_text, str) \
                or not isinstance(quote, str) or not quote:
            raise ValueError("source_uid, source_text and quote are required")
        if source_level not in {"L0", "L1"}:
            raise ValueError("source_level must be L0 or L1")
        if span_start is None:
            start = source_text.find(quote)
            if start < 0:
                raise ValueError("quote absent from original source")
            if source_text.find(quote, start + 1) >= 0:
                raise ValueError("repeated quote needs explicit span_start")
        else:
            if isinstance(span_start, bool) or not isinstance(span_start, int) or span_start < 0:
                raise ValueError("span_start must be a nonnegative integer")
            start = span_start
            if source_text[start:start + len(quote)] != quote:
                raise ValueError("quote does not match specified original span")
        return cls(source_uid, hashlib.sha256(source_text.encode("utf-8")).hexdigest(),
                   start, start + len(quote), quote, source_level)

    def verify(self, source_texts: Mapping[str, str]) -> bool:
        text = source_texts.get(self.source_uid)
        return (self.source_level in {"L0", "L1"} and isinstance(text, str)
                and isinstance(self.span_start, int) and not isinstance(self.span_start, bool)
                and isinstance(self.span_end, int) and not isinstance(self.span_end, bool)
                and 0 <= self.span_start < self.span_end <= len(text)
                and text[self.span_start:self.span_end] == self.quote
                and hashlib.sha256(text.encode("utf-8")).hexdigest() == self.source_content_hash)


@dataclass(frozen=True)
class FactRecord:
    fact_id: str
    scope_id: str
    subject_id: str  # Use the literal UNKNOWN when caller cannot establish identity.
    predicate: str
    value: str
    polarity: str  # positive | negative
    modality: str  # asserted | planned
    valid_from: Optional[str]  # ISO day; None is explicitly unknown.
    valid_to: Optional[str]  # Exclusive ISO day; None is open/unknown.
    time_precision: str  # day | unknown
    observed_at: Optional[str]  # Observation date, never inferred validity.
    condition: Optional[str]
    exception: Optional[str]
    event_id: Optional[str]
    evidence_refs: Tuple[EvidenceRef, ...]
    extraction_version: str
    extraction_status: str  # verified | proposed
    replaces_fact_id: Optional[str] = None  # Explicit update link, not inferred from dates.
    attribute_key: Optional[str] = None  # Required for config_value, e.g. access_token_ttl.

    def __post_init__(self):
        if any(not isinstance(x, str) or not x for x in (self.fact_id, self.scope_id, self.subject_id)):
            raise ValueError("fact, scope and subject IDs are required; use 'unknown' for unknown subject")
        if not isinstance(self.predicate, str) or self.predicate not in PREDICATES \
                or not isinstance(self.value, str) or not self.value:
            raise ValueError("unsupported predicate or empty value")
        if self.predicate == "config_value" and (not isinstance(self.attribute_key, str) or not self.attribute_key):
            raise ValueError("config_value requires attribute_key")
        if not isinstance(self.polarity, str) or self.polarity not in {"positive", "negative"} \
                or not isinstance(self.modality, str) or self.modality not in {"asserted", "planned"}:
            raise ValueError("invalid polarity or modality")
        if not isinstance(self.time_precision, str) or self.time_precision not in {"day", UNKNOWN}:
            raise ValueError("time_precision must be day or unknown")
        if self.time_precision == UNKNOWN and (self.valid_from is not None or self.valid_to is not None):
            raise ValueError("unknown precision cannot carry a date")
        for field in ("valid_from", "valid_to", "observed_at"):
            value = getattr(self, field)
            if value is not None:
                try:
                    parsed = date.fromisoformat(value)
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"{field} must be an ISO date or None") from exc
                if parsed.isoformat() != value:
                    raise ValueError(f"{field} must be a canonical ISO day")
        if self.valid_from and self.valid_to and self.valid_from >= self.valid_to:
            raise ValueError("valid_to is exclusive and must follow valid_from")
        if (not isinstance(self.evidence_refs, tuple) or not self.evidence_refs
                or not all(isinstance(ref, EvidenceRef) for ref in self.evidence_refs)):
            raise ValueError("at least one evidence reference is required")
        if not self.extraction_version or self.extraction_status not in {"verified", "proposed"}:
            raise ValueError("invalid extraction provenance")
        if self.replaces_fact_id == self.fact_id:
            raise ValueError("a fact cannot replace itself")


@dataclass(frozen=True)
class RelationDecision:
    relation: Relation
    newer_fact_id: Optional[str] = None
    older_fact_id: Optional[str] = None
    reason: str = ""


def _verified(fact: FactRecord, source_texts: Mapping[str, str]) -> bool:
    return fact.extraction_status == "verified" and all(ref.verify(source_texts) for ref in fact.evidence_refs)


def _same_validity(a: FactRecord, b: FactRecord) -> bool:
    return (a.time_precision == b.time_precision == "day"
            and a.valid_from is not None and a.valid_to is not None
            and a.valid_from == b.valid_from and a.valid_to == b.valid_to)


def _disjoint_validity(a: FactRecord, b: FactRecord) -> bool:
    return (a.time_precision == b.time_precision == "day"
            and ((a.valid_to is not None and b.valid_from is not None and a.valid_to <= b.valid_from)
                 or (b.valid_to is not None and a.valid_from is not None and b.valid_to <= a.valid_from)))


def _replacement(new: FactRecord, old: FactRecord) -> bool:
    return (new.replaces_fact_id == old.fact_id and new.predicate in REPLACEABLE
            and new.attribute_key == old.attribute_key
            and (new.predicate != "plan_event" or (new.event_id is not None and new.event_id == old.event_id))
            and new.valid_from is not None and old.valid_from is not None
            and new.time_precision == old.time_precision == "day"
            and new.valid_from > old.valid_from
            and new.observed_at is not None and old.observed_at is not None
            and new.observed_at >= old.observed_at)


def judge_relation(a: FactRecord, b: FactRecord,
                   source_texts: Mapping[str, str]) -> RelationDecision:
    """Conservatively classify two supplied facts; SUPERSEDES has explicit direction.

    No model/gold labels enter this function. Missing original source, stale
    quote, unknown identity/time, or an unsupported update becomes UNKNOWN.
    """
    if a.fact_id == b.fact_id:
        return RelationDecision(Relation.UNKNOWN, reason="duplicate fact_id")
    if not _verified(a, source_texts) or not _verified(b, source_texts):
        return RelationDecision(Relation.UNKNOWN, reason="unverified or stale evidence")
    if a.scope_id != b.scope_id:
        return RelationDecision(Relation.UNRELATED, reason="different scope")
    if UNKNOWN in {a.subject_id, b.subject_id}:
        return RelationDecision(Relation.UNKNOWN, reason="unknown subject")
    if a.subject_id != b.subject_id:
        return RelationDecision(Relation.UNRELATED, reason="different subject")
    if a.condition != b.condition or a.exception != b.exception:
        return RelationDecision(Relation.UNKNOWN, reason="different condition or exception")
    if a.modality != b.modality:
        return RelationDecision(Relation.UNKNOWN, reason="plan and assertion differ")
    if a.predicate != b.predicate:
        if a.event_id is not None and a.event_id == b.event_id:
            return RelationDecision(Relation.COMPLEMENTARY, reason="different attributes of one known event")
        return RelationDecision(Relation.UNRELATED, reason="different attributes without shared event")
    if a.attribute_key != b.attribute_key:
        if a.event_id is not None and a.event_id == b.event_id:
            return RelationDecision(Relation.COMPLEMENTARY, reason="different keys of one known event")
        return RelationDecision(Relation.UNRELATED, reason="different attribute keys")
    if a.event_id and b.event_id and a.event_id != b.event_id and a.predicate == "plan_event":
        return RelationDecision(Relation.UNRELATED, reason="distinct plan events")
    if _replacement(a, b):
        return RelationDecision(Relation.SUPERSEDES, a.fact_id, b.fact_id, "explicit dated replacement")
    if _replacement(b, a):
        return RelationDecision(Relation.SUPERSEDES, b.fact_id, a.fact_id, "explicit dated replacement")
    if a.replaces_fact_id or b.replaces_fact_id:
        return RelationDecision(Relation.UNKNOWN, reason="replacement link lacks valid dating or direction")
    if _disjoint_validity(a, b):
        return RelationDecision(Relation.UNRELATED, reason="disjoint validity intervals")
    same_claim = a.value == b.value and a.polarity == b.polarity
    same_event = a.event_id is not None and a.event_id == b.event_id
    if same_claim and (a.predicate != "plan_event" or same_event) and (
            _same_validity(a, b) or (same_event and a.valid_from == b.valid_from
                                     and a.valid_to == b.valid_to)):
        return RelationDecision(Relation.EQUIVALENT, reason="same claim, context and validity")
    if _same_validity(a, b):
        if a.predicate == "plan_event" and not same_event:
            return RelationDecision(Relation.UNKNOWN, reason="plan event identity missing")
        incompatible = ((a.value == b.value and a.polarity != b.polarity)
                        or (a.value != b.value and a.polarity == b.polarity == "positive"
                            and a.predicate in SINGLE_VALUED))
        if incompatible:
            return RelationDecision(Relation.CONTRADICTS, reason="incompatible claims in same interval")
    return RelationDecision(Relation.UNKNOWN, reason="validity or event identity insufficient")
