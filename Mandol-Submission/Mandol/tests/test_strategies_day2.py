from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from mandol.auto_builder import HierarchicalBuilderConfig, L1ExtractionResult
from mandol.auto_builder import l1_merge_extended as ext


def merge(*texts, mode="hybrid", subject="person", **options):
    rows = [L1ExtractionResult("session", "knowledge", text, str(i), [str(i)], {})
            for i, text in enumerate(texts)]
    config = HierarchicalBuilderConfig(
        dedup_strategy=mode, merge_scope_id="tenant", merge_similarity_threshold=0,
        merge_source_bindings={row.unit_uid: dict(scope_id="tenant", subject_id=subject,
                                                 event_id="event") for row in rows},
        merge_model="fixture", merge_base_url="https://localhost/v1", merge_api_key="fixture",
        **options)
    return ext.GradedMergeStrategy(mode).merge_result(config, rows)


@pytest.mark.parametrize("mode", ["traditional", "hybrid", "cloud_llm"])
@pytest.mark.parametrize("a,b", [
    ("有效期30分钟", "有效期30秒"), ("threshold -5", "threshold 5"),
    ("10 to 20", "20 to 10"), ("生产环境可用", "测试环境可用"),
    ("连接成功", "仅连接成功"), ("we can", "we can't"),
])
def test_filter_before_review(a, b, mode):
    result = merge(a, b, mode=mode)
    assert len(result.records) == 2
    assert result.audit["model_calls"] == result.audit["candidate_pairs"] == 0


def test_unknown_identity():
    result = merge("copy", "copy", subject="unknown")
    assert len(result.records) == 2
    assert result.audit["comparisons"] == 0


def test_preflight_reserves_budget_for_complete_group(monkeypatch):
    model = Mock(return_value=True)
    monkeypatch.setattr(ext, "_model_client", lambda config: nullcontext(object()))
    monkeypatch.setattr(ext, "_model_decision", model)
    result = merge("copy", "copy", "Copy", merge_max_model_calls=1)
    assert len(result.records) == 2
    assert result.audit["model_budget_skipped_groups"] == 1
    assert result.audit["errors"] == ["MODEL_BUDGET_EXCEEDED"]
    model.assert_not_called()


def test_candidate_budget():
    result = merge("copy", "copy", "copy", merge_max_candidate_groups=1)
    assert result.audit["candidate_pairs"] == 1
    assert "CANDIDATE_BUDGET_EXCEEDED" in result.audit["errors"]
    assert len(result.records) == 2


@pytest.mark.parametrize("body,finish", [
    ('{"equivalent":true}', "length"),
    ('{"equivalent":false,"equivalent":true}', "stop"),
    ('{"equivalent":true,"reason":"ok"}', "stop"),
    ('{"equivalent":1}', "stop"),
])
def test_ambiguous_reply_keeps_both(monkeypatch, body, finish):
    client = Mock()
    choice = SimpleNamespace(finish_reason=finish, message=SimpleNamespace(content=body))
    client.chat.completions.create.return_value = SimpleNamespace(choices=[choice])
    monkeypatch.setattr(ext, "_model_client", lambda config: nullcontext(client))
    result = merge("Copy", "copy")
    assert len(result.records) == 2
    assert result.audit["errors"] == ["MODEL_ERROR"]
