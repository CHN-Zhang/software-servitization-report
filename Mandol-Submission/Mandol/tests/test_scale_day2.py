import json
from pathlib import Path
import sys

import pytest


@pytest.mark.parametrize("mode, expected", [
    ("none", 20), ("safe_v1", 18), ("traditional", 16), ("hybrid", 18),
])
def test_scale(monkeypatch, mode, expected):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from examples.day2_scale import benchmark
    stats = benchmark(20, mode, 2)
    assert stats["output_count"] == expected
    assert stats["model_calls"] == 0
    assert stats["output_jsonl_bytes"] > 0
    assert len(stats["merge_ms"]) == 2
    assert stats["p95_ms"] is None


def test_scale_cli(monkeypatch, capsys):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from examples.day2_scale import main
    monkeypatch.setattr(sys, "argv", ["day2_scale", "--sizes", "10", "--modes", "none"])
    main()
    report = json.loads(capsys.readouterr().out)
    assert report["relations_dev"]["count"] == 48
    assert report["scale"][0]["input_count"] == 10
