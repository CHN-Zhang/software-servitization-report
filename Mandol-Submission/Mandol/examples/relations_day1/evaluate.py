"""Run python -m examples.relations_day1.evaluate from Mandol with PYTHONPATH=src.

Synthetic development fixtures for structured decisions only. Labels are provisional,
templates are shared, and extraction, update direction and persistence are not scored.
"""
import json

from mandol.auto_builder.fact_relation_v1 import EvidenceRef, FactRecord
from mandol.consolidation.relations import plan_pair
from .metrics import score


def cases():
    for service, key, old, new, extra, value in [
        ("relay", "buffer_kib", "64", "128", "workers", "3"),
        ("search", "max_hits", "50", "25", "timeout_ms", "500"),
        ("image", "width_px", "720", "960", "height_px", "480"),
        ("mailer", "retries", "3", "5", "delay_s", "30"),
    ]:
        variants = [
            ("duplicate", {}),
            ("complement", dict(attribute_key=extra, value=value)),
            ("update", dict(value=new, valid_from="2026-09-15", replaces_fact_id="a")),
            ("conflict", dict(value=new)),
            ("independent", dict(subject_id=service + "-backup")),
            ("unknown", dict(subject_id="unknown")),
            ("independent", dict(scope_id="other-team")),
            ("unknown", dict(condition="canary", value=new)),
            ("update", dict(value=new, valid_from="2026-09-20", replaces_fact_id="a")),
            ("duplicate", dict(observed_at="2026-09-09")),
            ("conflict", dict(polarity="negative")),
            ("complement", dict(attribute_key="replicas", value="2")),
        ]
        for i, (gold, changes) in enumerate(variants):
            sources = {}
            records = []
            for uid, patch in (("a", {}), ("b", changes)):
                fields = dict(scope_id="team", subject_id=service, predicate="config_value",
                              attribute_key=key, value=old, polarity="positive", modality="asserted",
                              valid_from="2026-09-01", valid_to="2026-10-01", time_precision="day",
                              condition=None, exception=None, event_id="release-9")
                fields.update(patch)
                fields.setdefault("observed_at", fields["valid_from"])
                text = sources[uid] = json.dumps(fields, sort_keys=True)
                ref = EvidenceRef.locate(uid, text, text, source_level="L0")
                records.append(FactRecord(uid, **fields, evidence_refs=(ref,),
                                          extraction_version="fixture", extraction_status="verified"))
            if i == 8:
                records.reverse()
            yield f"{service}-{i:02d}", gold, records, sources


def evaluate():
    gold, predicted = {}, {}
    for uid, label, (a, b), sources in cases():
        gold[uid] = label
        predicted[uid] = plan_pair(a, b, sources).decision.relation.value
    return score(gold, predicted)


if __name__ == "__main__":
    print(json.dumps(evaluate(), indent=2))
