import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    from examples.relations_day1.metrics import LABELS, score
finally:
    sys.path.pop(0)


def test_score():
    result = score({"a": "duplicate", "b": "update", "c": "unknown"},
                   {"c": "unknown", "b": "duplicate", "a": "duplicate"})
    assert result["accuracy"] == pytest.approx(2 / 3)
    assert result["macro_f1"] == pytest.approx(5 / 9)
    assert result["duplicate_false_positive_rate"] == 0.5
    assert result["unknown_prediction_rate"] == pytest.approx(1 / 3)


@pytest.mark.parametrize("predictions", [{}, {"x": "invalid"}, {"y": "update"}])
def test_invalid_predictions(predictions):
    with pytest.raises(ValueError):
        score({"x": "duplicate"}, predictions)


def test_development_cases(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from examples.relations_day1.evaluate import cases, evaluate
    dataset = list(cases())
    assert len({row[0] for row in dataset}) == len(dataset) == 48
    assert {row[1] for row in dataset} == set(LABELS)
    assert evaluate()["count"] == 48
