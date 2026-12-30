"""Offline, labeled L1 pair evaluation. Run with PYTHONPATH=src."""
import json

from mandol.auto_builder import HierarchicalAutoBuilder, HierarchicalBuilderConfig, L1ExtractionResult

# ID, expected equivalence, first text, second text, changed source constraints
CASES = [
    ("exact_en", True, "Lisa visited Beijing.", "Lisa visited Beijing.", {}),
    ("exact_zh", True, "今天完成了报告。", "今天完成了报告。", {}),
    ("case", True, "Visited Paris.", "visited Paris.", {}),
    ("reorder", True, "Alice visited Beijing in 2024.", "In 2024, Alice visited Beijing.", {}),
    ("spacing", True, "The meeting is on Friday.", "The meeting is on  Friday.", {}),
    ("paraphrase", True, "We bought a car.", "We purchased a car.", {}),
    ("subject", False, "I live in Beijing.", "I live in Beijing.", {"subject_id": "other"}),
    ("scope", False, "I live in Beijing.", "I live in Beijing.", {"scope_id": "elsewhere"}),
    ("event", False, "I went skiing.", "I went skiing.", {"event_id": "another"}),
    ("date", False, "I went skiing.", "I went skiing.", {"date": "2025-04-01"}),
    ("range", False, "I taught a class.", "I taught a class.", {"range": [5, 6]}),
    ("quantity", False, "计划购买12份材料", "计划购买13份材料", {}),
    ("negation", False, "We attended the meeting.", "We never attended the meeting.", {}),
    ("location", False, "The team met in the east wing.", "The team met in the west wing.", {}),
    ("time", False, "Her train arrived on Monday.", "Her train arrived on Sunday.", {}),
    ("different", False, "It rained.", "The class ended.", {}),
]


def evaluate(mode, level="balanced", **options):
    counts = dict(tp=0, fp=0, fn=0, tn=0, model_calls=0, errors=0)
    mistakes = []
    for case, expected, first, second, changes in CASES:
        proof = dict(subject_id="person", scope_id="owner", event_id="trip",
                     date="2025-03-01", range=[1, 2])
        config = HierarchicalBuilderConfig(
            dedup_strategy=mode, merge_scope_id="owner", merge_aggressiveness=level,
            merge_source_bindings={"a": proof, "b": {**proof, **changes}}, **options,
        )
        rows = [
            L1ExtractionResult(uid, "knowledge", content, uid, [uid],
                               {"extraction_style": "default"})
            for uid, content in (("a", first), ("b", second))
        ]
        result = HierarchicalAutoBuilder(config=config).merge_l1_result(rows)
        observed = len(result.records) == 1
        if observed != expected:
            mistakes.append(case)
        counts[("t" if observed == expected else "f") + ("p" if observed else "n")] += 1
        counts["model_calls"] += result.audit.get("model_calls", 0)
        counts["errors"] += int(bool(result.audit["errors"]))
    tp, fp, fn = counts["tp"], counts["fp"], counts["fn"]
    return {
        "strategy": mode, "level": level, **counts,
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall": tp / (tp + fn), "false_positive_rate": fp / (fp + counts["tn"]),
        "mistakes": mistakes,
    }


if __name__ == "__main__":
    print(json.dumps(evaluate("safe_v1")))
    for level in ("conservative", "balanced", "aggressive"):
        print(json.dumps(evaluate("traditional", level)))
