"""Six-way relation scoring. Gold and predictions are keyed by case ID."""

LABELS = ("duplicate", "complement", "update", "conflict", "independent", "unknown")


def score(gold, predictions):
    """Use zero for undefined per-class metrics, macro average over gold classes."""
    if not gold or gold.keys() != predictions.keys():
        raise ValueError("Expected exactly one prediction per case and nonempty gold")
    matrix = {label: dict.fromkeys(LABELS, 0) for label in LABELS}
    for uid, actual in gold.items():
        predicted = predictions[uid]
        if actual not in LABELS or predicted not in LABELS:
            raise ValueError(f"Invalid relation for {uid}")
        matrix[actual][predicted] += 1
    per_class = {}
    n = len(gold)
    for label, row in matrix.items():
        tp = row[label]
        support = sum(row.values())
        selected = sum(r[label] for r in matrix.values())
        per_class[label] = {
            "support": support,
            "precision": tp / max(1, selected),
            "recall": tp / max(1, support),
            "f1": 2 * tp / max(1, support + selected),
        }
    present = [v["f1"] for v in per_class.values() if v["support"]]
    negatives = n - per_class["duplicate"]["support"]
    fp = sum(row["duplicate"] for k, row in matrix.items() if k != "duplicate")
    return {
        "count": n,
        "confusion_gold_by_predicted": matrix,
        "per_class": per_class,
        "accuracy": sum(matrix[k][k] for k in LABELS) / n,
        "macro_f1": sum(present) / len(present),
        "duplicate_false_positive_rate": fp / negatives if negatives else None,
        "unknown_prediction_rate": sum(row["unknown"] for row in matrix.values()) / n,
    }
