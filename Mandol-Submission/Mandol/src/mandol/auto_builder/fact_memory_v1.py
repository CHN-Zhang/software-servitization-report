"""T08 opt-in fact extraction, organization and graph persistence.

Rules are deliberately narrow. They match a named value inside an asserted
speaker segment, preserve the exact source span, and never read evaluation gold.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import re
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from ..core.memory_unit import MemoryUnit
from .fact_relation_v1 import EvidenceRef, FactRecord, Relation, RelationDecision

from .graph_write_queue import GraphWriteQueue, GraphWriteRequest


FACT_SPACE = "fact_memory:v1:facts"
RELATION_SPACE = "fact_memory:v1:relations"
SUMMARY_SPACE = "fact_memory:v1:summaries"
FACT_VERSION = "fact_v1/1.0"


def _hash(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class FactRule:
    rule_id: str
    predicate: str
    attribute_key: Optional[str]
    pattern: str
    modality: str = "asserted"
    polarity: str = "positive"
    update_cue: Optional[str] = None

    def __post_init__(self):
        if not self.rule_id or not self.pattern:
            raise ValueError("rule_id and pattern are required")
        compiled = re.compile(self.pattern)
        if "value" not in compiled.groupindex:
            raise ValueError("fact rule must capture a named value group")
        if self.update_cue is not None and self.update_cue not in self.pattern:
            raise ValueError("update cue must be literal in pattern")


@dataclass(frozen=True)
class ExtractedFact:
    fact: FactRecord
    rule_id: str
    source_uid: str


def _answer_segment(text: str, marker: str) -> Optional[Tuple[str, int]]:
    start = text.rfind(marker)
    return None if start < 0 else (text[start + len(marker):], start + len(marker))


def extract_facts(units: Sequence[MemoryUnit], *, scope_id: str,
                  source_bindings: Mapping[str, Mapping[str, Any]],
                  rules: Sequence[FactRule], answer_marker: str = "评审：",
                  prior_facts: Sequence[FactRecord] = ()) -> Tuple[List[ExtractedFact], Dict[str, str], Dict[str, int]]:
    if not scope_id or not answer_marker:
        raise ValueError("scope_id and answer_marker are required")
    if len({r.rule_id for r in rules}) != len(rules):
        raise ValueError("duplicate fact rule_id")
    if len({u.uid for u in units}) != len(units):
        raise ValueError("duplicate L0 source UID")
    sources: Dict[str, str] = {}
    extracted: List[ExtractedFact] = []
    audit = {"input_sources": len(units), "unbound_sources": 0, "no_answer_segment": 0,
             "rule_matches": 0, "unsupported_sources": 0}
    for unit in sorted(units, key=lambda u: u.uid):
        text = unit.raw_data.get("text_content")
        if not isinstance(text, str) or not text:
            audit["unsupported_sources"] += 1
            continue
        sources[unit.uid] = text
        binding = source_bindings.get(unit.uid)
        if not binding or binding.get("scope_id") != scope_id or not binding.get("subject_id"):
            audit["unbound_sources"] += 1
            continue
        segment = _answer_segment(text, answer_marker)
        if segment is None:
            audit["no_answer_segment"] += 1
            continue
        answer, answer_start = segment
        for rule in rules:
            for match in re.finditer(rule.pattern, answer):
                value = match.group("value")
                quote = match.group(0)
                absolute_start = answer_start + match.start()
                ref = EvidenceRef.locate(unit.uid, text, quote, source_level="L0", span_start=absolute_start)
                condition = match.groupdict().get("condition")
                exception = match.groupdict().get("exception")
                effective = binding.get("effective_from")
                observed = unit.metadata.get("session_date")
                if effective is not None and (not isinstance(effective, str) or not effective):
                    raise ValueError("effective_from must be an ISO day or absent")
                fingerprint = [scope_id, unit.uid, absolute_start, rule.rule_id, value]
                fact_id = "fact_" + _hash(fingerprint)[:24]
                fact = FactRecord(
                    fact_id=fact_id, scope_id=scope_id, subject_id=binding["subject_id"],
                    predicate=rule.predicate, attribute_key=rule.attribute_key, value=value,
                    polarity=rule.polarity, modality=rule.modality,
                    valid_from=effective, valid_to=None,
                    time_precision="day" if effective else "unknown", observed_at=observed,
                    condition=condition, exception=exception,
                    event_id=binding.get("event_id"), evidence_refs=(ref,),
                    extraction_version=FACT_VERSION + "/" + rule.rule_id,
                    extraction_status="verified")
                extracted.append(ExtractedFact(fact, rule.rule_id, unit.uid))
                audit["rule_matches"] += 1
    extracted.sort(key=lambda x: ((x.fact.observed_at or ""), x.source_uid,
                                  x.fact.evidence_refs[0].span_start, x.rule_id))
    _attach_explicit_versions(extracted, rules, prior_facts)
    for item in extracted:
        if not verify_extracted_fact(item, sources, rules):
            raise ValueError("fact is not supported by its configured rule and source")
    return extracted, sources, audit


def verify_extracted_fact(item: ExtractedFact, sources: Mapping[str, str],
                          rules: Sequence[FactRule], answer_marker: str = "评审：") -> bool:
    """Check the value and claim span against the exact extraction rule."""
    rule = next((r for r in rules if r.rule_id == item.rule_id), None)
    if rule is None or item.source_uid not in sources or len(item.fact.evidence_refs) != 1:
        return False
    ref = item.fact.evidence_refs[0]
    if ref.source_uid != item.source_uid or not ref.verify(sources):
        return False
    segment = _answer_segment(sources[item.source_uid], answer_marker)
    if segment is None or ref.span_start < segment[1]:
        return False
    match = re.fullmatch(rule.pattern, ref.quote)
    if match is None:
        return False
    base = (match.group("value") == item.fact.value
            and rule.predicate == item.fact.predicate
            and rule.attribute_key == item.fact.attribute_key
            and rule.modality == item.fact.modality and rule.polarity == item.fact.polarity)
    if (match.groupdict().get("condition") or None) != item.fact.condition:
        return False
    if (match.groupdict().get("exception") or None) != item.fact.exception:
        return False
    return base


def _attach_explicit_versions(items: List[ExtractedFact], rules: Sequence[FactRule],
                              prior_facts: Sequence[FactRecord] = ()) -> None:
    by_rule = {r.rule_id: r for r in rules}
    for index, item in enumerate(items):
        rule = by_rule[item.rule_id]
        fact = item.fact
        if not rule.update_cue or rule.update_cue not in fact.evidence_refs[0].quote or not fact.valid_from:
            continue
        earlier = list(prior_facts) + [prior.fact for prior in items[:index]]
        candidates = [prior for prior in earlier
                      if prior.scope_id == fact.scope_id and prior.subject_id == fact.subject_id
                      and prior.predicate == fact.predicate
                      and prior.attribute_key == fact.attribute_key
                      and prior.condition == fact.condition and prior.modality == fact.modality
                      and prior.valid_from and prior.valid_from < fact.valid_from]
        if not candidates:
            continue
        latest_date = max(c.valid_from for c in candidates)
        latest = [c for c in candidates if c.valid_from == latest_date]
        # Repeated observations of the same known event/value are one version.
        identities = {(c.value, c.event_id, c.condition) for c in latest}
        if len(identities) != 1:
            continue
        representative = min(latest, key=lambda c: c.fact_id)
        updated = FactRecord(**(asdict(fact) | {
            "evidence_refs": fact.evidence_refs,
            "replaces_fact_id": representative.fact_id,
        }))
        items[index] = ExtractedFact(updated, item.rule_id, item.source_uid)


def _relation_records(facts: Sequence[FactRecord], sources: Mapping[str, str], *, audit=None) -> List[Tuple[str, str, RelationDecision]]:
    from ..consolidation.relations import storage_decision
    unknown = 0
    records = []
    ordered = sorted(facts, key=lambda f: f.fact_id)
    for i, a in enumerate(ordered):
        for b in ordered[i + 1:]:

            decision = storage_decision(a, b, sources)
            unknown += decision.relation == Relation.UNKNOWN
            if decision.relation not in {Relation.UNRELATED, Relation.UNKNOWN}:
                records.append((a.fact_id, b.fact_id, decision))
    if audit is not None:
        audit['unknown_pairs'] = unknown
    return records


def rebuild_summary(facts: Sequence[FactRecord], relations: Sequence[Tuple[str, str, RelationDecision]]) -> Tuple[str, List[str]]:
    """Pure templated summary, preserving historical versions and fact IDs."""
    old = {d.older_fact_id for _, _, d in relations if d.relation == Relation.SUPERSEDES}
    grouped: Dict[Tuple[Any, ...], List[FactRecord]] = {}
    for fact in facts:
        key = (fact.scope_id, fact.subject_id, fact.predicate, fact.attribute_key,
               fact.value, fact.polarity, fact.modality, fact.valid_from, fact.valid_to,
               fact.condition, fact.exception, fact.event_id)
        grouped.setdefault(key, []).append(fact)
    lines = []
    all_ids = []
    for group in sorted(grouped.values(), key=lambda g: (g[0].subject_id, g[0].attribute_key or "",
                                                       g[0].valid_from or "", g[0].value)):
        first = group[0]
        ids = sorted(f.fact_id for f in group)
        all_ids.extend(ids)
        sources = sorted({ref.source_uid for f in group for ref in f.evidence_refs})
        status = "历史版本" if any(uid in old for uid in ids) else "保留版本"
        context = f"；条件={first.condition}" if first.condition else ""
        exception = f"；例外={first.exception}" if first.exception else ""
        event = f"；事件={first.event_id}" if first.event_id else ""
        effective = f"；生效={first.valid_from}" if first.valid_from else "；生效时间未知"
        label = first.attribute_key or first.predicate
        lines.append(f"{first.subject_id} {label}={first.value}（{status}；极性={first.polarity}；模态={first.modality}"
                     f"{effective}{context}{exception}{event}；证据={','.join(sources)}）")
    return "\n".join(lines), sorted(all_ids)


def _unit(uid: str, text: str, metadata: Dict[str, Any]) -> MemoryUnit:
    return MemoryUnit(uid, {"text_content": text}, metadata)


class FactMemoryBuilder:
    """Build a fact tower beside the existing L1/L2 towers on a real graph."""

    def __init__(self, graph: Any, *, scope_id: str,
                 source_bindings: Mapping[str, Mapping[str, Any]],
                 rules: Sequence[FactRule], answer_marker: str = "评审："):
        self.graph, self.scope_id = graph, scope_id
        self.source_bindings, self.rules = source_bindings, tuple(rules)
        self.answer_marker = answer_marker

    def build_from_l0_units(self, units: Sequence[MemoryUnit],
                            graph_writer: Optional[GraphWriteQueue] = None) -> Dict[str, Any]:
        for unit in units:
            stored = self.graph.get_unit(unit.uid)
            if stored is None or stored.raw_data.get("text_content") != unit.raw_data.get("text_content"):
                raise ValueError("all original L0 sources must already exist unchanged in graph")
        prior_units = [u for u in self.graph.get_units_in_memory_space(FACT_SPACE)
                       if u.metadata.get("fact_record", {}).get("scope_id") == self.scope_id] \
                      if FACT_SPACE in self.graph.semantic_map.memory_spaces else []
        if prior_units:
            verify_fact_graph(self.graph, self.scope_id)
        prior_facts = []
        prior_sources = {}
        for unit in prior_units:
            payload = dict(unit.metadata["fact_record"])
            payload["evidence_refs"] = tuple(EvidenceRef(**ref) for ref in payload["evidence_refs"])
            fact = FactRecord(**payload)
            prior_facts.append(fact)
            for ref in fact.evidence_refs:
                prior_sources[ref.source_uid] = self.graph.get_unit(ref.source_uid).raw_data["text_content"]
        extracted, sources, audit = extract_facts(
            units, scope_id=self.scope_id, source_bindings=self.source_bindings,
            rules=self.rules, answer_marker=self.answer_marker, prior_facts=prior_facts)
        sources = {**prior_sources, **sources}
        all_facts = {fact.fact_id: fact for fact in prior_facts}
        all_facts.update((item.fact.fact_id, item.fact) for item in extracted)
        facts = list(all_facts.values())
        relations = _relation_records(facts, sources, audit=audit)
        summary, fact_ids = rebuild_summary(facts, relations)
        for space in (FACT_SPACE, RELATION_SPACE, SUMMARY_SPACE):
            self.graph.create_memory_space_in_map(space)
        requests = []
        edges = []
        for item in extracted:
            fact = item.fact
            uid = fact.fact_id
            metadata = {"fact_record": asdict(fact), "rule_id": item.rule_id,
                        "rule": asdict(next(r for r in self.rules if r.rule_id == item.rule_id)),
                        "answer_marker": self.answer_marker,
                        "source_binding": dict(self.source_bindings[item.source_uid]),
                        "source_uids": [item.source_uid], "fact_version": FACT_VERSION}
            requests.append((_unit(uid, item.fact.evidence_refs[0].quote, metadata), FACT_SPACE))
            edges.append((uid, item.source_uid, "fact_evidence"))
        for a_id, b_id, decision in relations:
            uid = "fact_relation_" + _hash([a_id, b_id, decision.relation.value])[:24]
            metadata = {"fact_ids": [a_id, b_id], "relation": decision.relation.value,
                        "scope_id": self.scope_id,
                        "newer_fact_id": decision.newer_fact_id,
                        "older_fact_id": decision.older_fact_id, "reason": decision.reason}
            requests.append((_unit(uid, f"{decision.relation.value}: {a_id}, {b_id}", metadata), RELATION_SPACE))
            edges.extend([(uid, a_id, "relation_member"), (uid, b_id, "relation_member")])
        summary_uid = None
        if facts:
            summary_uid = "fact_summary_" + _hash(self.scope_id)[:24]
            source_uids = sorted({ref.source_uid for fact in facts for ref in fact.evidence_refs})
            metadata = {"fact_ids": fact_ids, "source_uids": source_uids,
                        "scope_id": self.scope_id, "fact_version": FACT_VERSION}
            requests.append((_unit(summary_uid, summary, metadata), SUMMARY_SPACE))
            edges.extend((summary_uid, fact_id, "summary_fact") for fact_id in fact_ids)
        pending = []
        for unit, space in requests:
            current = self.graph.get_unit(unit.uid)
            if current is not None:
                if space == SUMMARY_SPACE and current.metadata.get("scope_id") == self.scope_id:
                    if _hash(current.raw_data) != _hash(unit.raw_data) or _hash(current.metadata) != _hash(unit.metadata):
                        pending.append(GraphWriteRequest(unit=unit, space_names=[space], source="fact_memory_v1"))
                elif _hash(current.raw_data) != _hash(unit.raw_data) or _hash(current.metadata) != _hash(unit.metadata):
                    raise ValueError("existing fact UID has different content")
            else:
                pending.append(GraphWriteRequest(unit=unit, space_names=[space], source="fact_memory_v1"))
        if graph_writer is None:
            with GraphWriteQueue(self.graph, name="FactGraphWriter") as writer:
                writer.enqueue_many(pending)
                writer.drain()
        else:
            graph_writer.enqueue_many(pending)
            graph_writer.drain()
        for source, target, kind in edges:
            if self.graph.get_unit(source) is None or self.graph.get_unit(target) is None:
                raise ValueError("fact graph reference target missing")
            if self.graph.get_relationship(source, target, kind) is None:
                if not self.graph.add_relationship(source, target, kind):
                    raise ValueError("fact graph edge write failed")
        if graph_writer is None and pending:
            self.graph.build_semantic_map_index()
        audit.update({"facts": len(facts), "relations": len(relations),
                      "new_facts": len({item.fact.fact_id for item in extracted} - {fact.fact_id for fact in prior_facts}),
                      "summaries": 1 if summary_uid else 0,


                      "new_units": len(pending), "summary_uid": summary_uid})
        return audit


def verify_fact_graph(graph: Any, scope_id: str) -> Dict[str, int]:
    """After load, verify every fact/summary reference and deterministic text."""
    facts = [u for u in graph.get_units_in_memory_space(FACT_SPACE) if u.metadata.get("fact_record", {}).get("scope_id") == scope_id]
    relation_units = [u for u in graph.get_units_in_memory_space(RELATION_SPACE)
                      if u.metadata.get("scope_id") == scope_id]
    summaries = [u for u in graph.get_units_in_memory_space(SUMMARY_SPACE) if u.metadata.get("scope_id") == scope_id]
    source_texts = {}
    restored = []
    for unit in facts:
        record = dict(unit.metadata["fact_record"])
        record["evidence_refs"] = tuple(EvidenceRef(**ref) for ref in record["evidence_refs"])
        fact = FactRecord(**record)
        if fact.fact_id != unit.uid:
            raise ValueError("fact UID mismatch")
        rule = FactRule(**unit.metadata["rule"])
        source_uid = unit.metadata["source_uids"][0]
        binding = unit.metadata["source_binding"]
        if (binding.get("scope_id") != scope_id or binding.get("subject_id") != fact.subject_id
                or binding.get("effective_from") != fact.valid_from
                or binding.get("event_id") != fact.event_id):
            raise ValueError("fact source binding mismatch")
        for ref in fact.evidence_refs:
            source = graph.get_unit(ref.source_uid)
            if source is None:
                raise ValueError("fact source missing")
            source_texts[ref.source_uid] = source.raw_data["text_content"]
            if not ref.verify(source_texts) or graph.get_relationship(unit.uid, ref.source_uid, "fact_evidence") is None:
                raise ValueError("fact evidence broken")
            if source.metadata.get("session_date") != fact.observed_at:
                raise ValueError("fact observation date differs from source")
        if (unit.raw_data.get("text_content") != fact.evidence_refs[0].quote
                or not verify_extracted_fact(ExtractedFact(fact, rule.rule_id, source_uid),
                                             source_texts, (rule,), unit.metadata["answer_marker"])):
            raise ValueError("fact value is unsupported by its source rule")
        restored.append(fact)
    relation_ids = {u.uid for u in relation_units}
    expected_relations = _relation_records(restored, source_texts)
    for a_id, b_id, decision in expected_relations:
        uid = "fact_relation_" + _hash([a_id, b_id, decision.relation.value])[:24]
        relation = graph.get_unit(uid)
        if uid not in relation_ids or relation is None \
                or relation.metadata.get("relation") != decision.relation.value \
                or relation.metadata.get("newer_fact_id") != decision.newer_fact_id \
                or relation.metadata.get("older_fact_id") != decision.older_fact_id \
                or relation.raw_data.get("text_content") != f"{decision.relation.value}: {a_id}, {b_id}" \
                or graph.get_relationship(uid, a_id, "relation_member") is None \
                or graph.get_relationship(uid, b_id, "relation_member") is None:
            raise ValueError("fact relation reference broken")
    if len(relation_units) != len(expected_relations):
        raise ValueError("unexpected relation units")
    summary_text, ids = rebuild_summary(restored, expected_relations)
    for unit in summaries:
        source_uids = sorted({ref.source_uid for fact in restored for ref in fact.evidence_refs})
        expected_uid = "fact_summary_" + _hash(scope_id)[:24]
        if (unit.uid != expected_uid or unit.metadata["fact_ids"] != ids
                or unit.metadata["source_uids"] != source_uids
                or unit.raw_data["text_content"] != summary_text):
            raise ValueError("fact summary differs from referenced facts")
        for fact_id in ids:
            if graph.get_relationship(unit.uid, fact_id, "summary_fact") is None:
                raise ValueError("summary fact edge missing")
    if restored and len(summaries) != 1:
        raise ValueError("expected one fact summary per scope")
    return {"facts": len(restored), "relations": len(expected_relations), "summaries": len(summaries)}
