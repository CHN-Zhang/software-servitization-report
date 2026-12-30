"""Strategy registry, built-ins and adapters for existing list-returning plugins."""
import copy
from dataclasses import replace
from inspect import getattr_static
from threading import RLock
from typing import Protocol

from .l1_merge_adapter import merge_l1_records
from .l1_merge_contracts import ContractError, MergeResult, STRATEGIES as BUILTIN_NAMES
from .l1_merge_extended import GradedMergeStrategy
from .adaptive_hybrid import AdaptiveHybrid


class L1MergeStrategy(Protocol):
    name: str

    def merge(self, builder, records, custom_prompt=None): ...


class ResultStrategy(Protocol):
    name: str

    def merge_result(self, config, records, custom_prompt=None) -> MergeResult: ...


class KeepAllStrategy:
    name = "none"

    def merge_result(self, config, records, custom_prompt=None):
        return MergeResult(records, {
            "uid_map": [(r.unit_uid, r.unit_uid) for r in records],
        })


class OriginalMergeStrategy:
    """The replay implementation still needs the builder's original LLM hooks."""
    name = "original"

    def merge(self, builder, records, custom_prompt=None):
        try:
            mapping = {record.unit_uid: record.unit_uid for record in records}
            worker = copy.copy(builder)
            worker.config = replace(builder.config, enable_deduplication=True)
            worker._build_stats = dict(builder._build_stats)
            worker._legacy_uid_map = mapping
            output = worker.deduplicate_l1(copy.deepcopy(records), custom_prompt)
            return MergeResult(output, {"uid_map": sorted(mapping.items())})
        except Exception:
            return MergeResult(copy.deepcopy(records), {
                "status": "batch_fallback", "errors": ["ORIGINAL_ERROR"], "uid_map": [],
            })


class SafeMergeStrategy:
    name = "safe_v1"

    def merge_result(self, config, records, custom_prompt=None):
        output, audit = merge_l1_records(
            records, scope_id=config.merge_scope_id,
            source_bindings=config.merge_source_bindings,
            extraction_style=config.extraction_style,
            max_candidate_groups=config.merge_max_candidate_groups,
        )
        return MergeResult(output, audit)


STRATEGIES = {strategy.name: strategy for strategy in (
    KeepAllStrategy(), OriginalMergeStrategy(), SafeMergeStrategy(), AdaptiveHybrid(),
    GradedMergeStrategy("traditional"), GradedMergeStrategy("cloud_llm"),
    GradedMergeStrategy("local_llm"), GradedMergeStrategy("hybrid"),
)}
_registry_lock = RLock()


def register_merge_strategy(strategy):
    """Register one reusable, stateless strategy in this process."""
    name = getattr(strategy, "name", None)
    if not isinstance(name, str) or not name.strip() or name != name.strip():
        raise ValueError("Strategy name must be a nonempty trimmed string")
    if isinstance(strategy, type) or not any(
        callable(getattr(strategy, method, None)) for method in ("merge_result", "merge")
    ):
        raise TypeError("Provide a strategy instance with merge_result or merge")
    with _registry_lock:
        if name in BUILTIN_NAMES or name in STRATEGIES:
            raise ValueError(f"Reserved or registered strategy: {name}")
        STRATEGIES[name] = strategy


def unregister_merge_strategy(name):
    with _registry_lock:
        if name in BUILTIN_NAMES or name not in STRATEGIES:
            raise ValueError(f"Cannot unregister strategy: {name}")
        return STRATEGIES.pop(name)


def get_merge_strategy(name):
    with _registry_lock:
        if name not in STRATEGIES:
            raise ContractError("INVALID_CONFIG", f"Unknown merge strategy: {name}")
        return STRATEGIES[name]


def list_merge_strategies():
    with _registry_lock:
        return (*STRATEGIES, "custom")


def execute_strategy(strategy, builder, originals, prompt):
    """New strategies receive config only. Adapt legacy list-based plugins."""
    if getattr_static(strategy, "merge_result", None) is not None and callable(strategy.merge_result):
        result = strategy.merge_result(builder.config, copy.deepcopy(originals), prompt)
        if not isinstance(result, MergeResult):
            raise TypeError("merge_result must return MergeResult")
        return result
    output = strategy.merge(builder, copy.deepcopy(originals), prompt)
    if isinstance(output, MergeResult):
        return output
    return MergeResult(list(output), dict(builder.last_merge_audit))
