"""Frozen L1 merge contract 1.0; no merge policy or graph/storage operations.

Boundary failures raise ContractError. The future orchestration wrapper must
catch them and preserve its original inputs. check_plan_structure is NOT the
semantic PlanValidator and never authorizes deletion. See MERGE_CONTRACT_V1.md.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from functools import cached_property
import hashlib
import json
import math
from typing import Any, Protocol, Sequence

CONTRACT_VERSION = "1.0"
STRATEGIES = ("none", "original", "safe_v1", "traditional", "cloud_llm", "local_llm", "hybrid", "adaptive_hybrid", "custom")


@dataclass
class MergeResult:
    """Records and audit for one invocation, independent of builder state."""
    records: list
    audit: dict[str, Any] = field(default_factory=dict)


def conflicting_metadata(sources):
    """Compare explicit constraints across summaries and their source bindings."""
    for key in ("session_date", "date", "start_date", "end_date", "time_range",
                "scope", "range", "location", "extraction_style"):
        known = [source[key] for source in sources if source.get(key) is not None]
        if known and any(value != known[0] for value in known):
            return True
    return False


class ContractError(ValueError):
    def __init__(self, code: str, detail: str):
        self.code = code
        super().__init__(f"{code}: {detail}")


def _require(condition: bool, code: str, detail: str) -> None:
    if not condition:
        raise ContractError(code, detail)


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def canonical_json(value: Any) -> str:
    """Strict JSON, UTF-8 hash input; no whitespace/Unicode text normalization."""
    def check(item: Any) -> None:
        if item is None or type(item) in (str, bool, int):
            return
        if type(item) is float and math.isfinite(item):
            return
        if type(item) in (list, tuple):
            for child in item:
                check(child)
            return
        if type(item) is dict and all(type(key) is str for key in item):
            for child in item.values():
                check(child)
            return
        raise ContractError("INVALID_SCHEMA", "Value is not strict JSON")
    check(value)
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def resolve_strategy(explicit: str | None, legacy_enabled: bool = False) -> str:
    """Explicit strategy wins; absent explicit preserves the old boolean flag."""
    if explicit is not None:
        _require(_text(explicit), "INVALID_CONFIG", "Unknown strategy")
        if explicit not in STRATEGIES:
            if not __package__:
                raise ContractError("INVALID_CONFIG", "Unknown strategy")
            from .l1_merge_strategies import get_merge_strategy
            get_merge_strategy(explicit)
        return explicit
    _require(type(legacy_enabled) is bool, "INVALID_CONFIG", "Legacy switch must be bool")
    return "original" if legacy_enabled else "none"


@dataclass(frozen=True)
class MergeContext:
    scope_id: str | None
    policy_version: str = "safe_v1/1.0"
    extraction_style: str = "default"
    reference_time: str | None = None
    max_candidate_groups: int = 1000
    max_model_calls: int = 0


@dataclass(frozen=True)
class L1Snapshot:
    uid: str
    session_id: str
    summary_type: str
    content: str
    source_unit_uids: tuple[str, ...]
    metadata_json: str
    is_structured: bool
    scope_id: str | None
    subject_id: str | None

    # Snapshots contain only immutable values. Per-instance caching keeps
    # repeated validation cheap without retaining user data across batches.
    # dataclasses.replace constructs a fresh instance without cached values.
    @cached_property
    def fingerprint(self) -> str:
        return digest(asdict(self))

    @cached_property
    def content_hash(self) -> str:
        return hashlib.sha256(self.content.encode("utf-8")).hexdigest()


def snapshot_l1(record: Any, *, scope_id: str | None, subject_id: str | None = None) -> L1Snapshot:
    """Detach a real L1 object without inferring owner/scope/subject from metadata.

    Caller bindings are assertions from a trusted adapter, not authentication.
    None means unknown. subject_id asserts a verified single subject for ALL
    facts; assigning the conversation owner to a multi-person summary is invalid.
    """
    try:
        uid, session, kind = record.unit_uid, record.session_id, record.summary_type
        content, sources = record.content, record.source_unit_uids
        metadata, structured = record.metadata, record.is_structured
    except AttributeError as exc:
        raise ContractError("INVALID_INPUT", "Not an L1 record") from exc
    _require(all(_text(x) for x in (uid, session, kind)), "INVALID_INPUT", "Missing L1 identifier/type")
    _require(type(content) is str and type(structured) is bool and type(metadata) is dict,
             "INVALID_INPUT", "Invalid content/metadata/structured flag")
    _require(type(sources) in (list, tuple) and all(_text(x) for x in sources),
             "INVALID_INPUT", "Invalid source UID list")
    _require(all(x is None or _text(x) for x in (scope_id, subject_id)), "INVALID_INPUT", "Invalid caller binding")
    return L1Snapshot(uid, session, kind, content, tuple(sources), canonical_json(metadata),
                      structured, scope_id, subject_id)


def batch_fingerprint(records: Sequence[L1Snapshot]) -> str:
    ids = [r.uid for r in records]
    _require(len(set(ids)) == len(ids), "DUPLICATE_INPUT_UID", "UIDs must be unique")
    return digest(sorted((r.uid, r.fingerprint) for r in records))


def context_fingerprint(context: MergeContext) -> str:
    _require(isinstance(context, MergeContext), "INVALID_CONFIG", "Expected MergeContext")
    _require(_text(context.policy_version) and _text(context.extraction_style), "INVALID_CONFIG", "Missing context version/style")
    _require(context.scope_id is None or _text(context.scope_id), "INVALID_CONFIG", "Invalid scope")
    _require(context.reference_time is None or _text(context.reference_time), "INVALID_CONFIG", "Invalid reference time")
    _require(all(type(n) is int and n >= 0 for n in (context.max_candidate_groups, context.max_model_calls)),
             "INVALID_CONFIG", "Budgets must be nonnegative integers")
    return digest(asdict(context))


def skip_reason(record: L1Snapshot, context: MergeContext) -> str | None:
    """Pre-semantic group eligibility only; None is not proof of equivalence."""
    meta = json.loads(record.metadata_json)
    style = meta.get("extraction_style")
    if record.is_structured or record.summary_type == "structured" or record.content.lstrip().startswith(("{", "[", "```")):
        return "UNSUPPORTED_STRUCTURED"
    if context.extraction_style != "default" or style != "default":
        return "UNSUPPORTED_STYLE"
    if not record.content.strip():
        return "EMPTY_CONTENT"
    if not record.source_unit_uids:
        return "MISSING_SOURCES"
    if record.subject_id is None:
        return "UNKNOWN_SUBJECT"
    return None


@dataclass(frozen=True)
class CandidateGroup:
    members: tuple[str, ...]


def parse_candidate_groups(text: str, max_groups: int = 1000) -> tuple[CandidateGroup, ...]:
    """safe_v1 proposal wire format only: {\"groups\": [[\"uid\", \"uid\"]]}.

    A proposal carries no scope/subject assertions, hashes, gold labels or delete
    requests. Unknown IDs and overlapping final groups are checked separately.
    """
    _require(type(text) is str, "INVALID_SCHEMA", "Proposal must be JSON text")
    _require(type(max_groups) is int and max_groups >= 0, "INVALID_CONFIG", "Invalid group budget")
    def pairs(items: list[tuple[str, Any]]) -> dict:
        result = {}
        for key, value in items:
            _require(key not in result, "INVALID_JSON", "Duplicate JSON key")
            result[key] = value
        return result
    try:
        data = json.loads(text, object_pairs_hook=pairs)
    except (ValueError, RecursionError) as exc:
        if isinstance(exc, ContractError):
            raise
        raise ContractError("INVALID_JSON", "Proposal cannot be parsed") from exc
    canonical_json(data)
    _require(type(data) is dict and set(data) == {"groups"} and type(data["groups"]) is list,
             "INVALID_SCHEMA", "Expected only a groups array")
    _require(len(data["groups"]) <= max_groups, "BUDGET_EXCEEDED", "Too many proposals")
    groups = []
    for members in data["groups"]:
        _require(type(members) is list and len(members) >= 2 and all(_text(u) for u in members),
                 "INVALID_SCHEMA", "Candidate needs at least two string UIDs")
        _require(len(set(members)) == len(members), "DUPLICATE_MEMBER", "Repeated candidate UID")
        groups.append(CandidateGroup(tuple(members)))
    return tuple(groups)


@dataclass(frozen=True)
class InputStamp:
    uid: str
    content_hash: str
    fingerprint: str


def input_stamps(records: Sequence[L1Snapshot]) -> tuple[InputStamp, ...]:
    _require(len({r.uid for r in records}) == len(records), "DUPLICATE_INPUT_UID", "UIDs must be unique")
    return tuple(InputStamp(r.uid, r.content_hash, r.fingerprint) for r in sorted(records, key=lambda r: r.uid))


@dataclass(frozen=True)
class PlannedGroup:
    members: tuple[str, ...]
    representative_uid: str
    source_unit_uids: tuple[str, ...]
    reason: str


def group_skip_reason(group: PlannedGroup, records: Sequence[L1Snapshot], context: MergeContext) -> str | None:
    """Use only after structural checking. Unknown subject is a local abstention."""
    by_uid = {r.uid: r for r in records}
    members = [by_uid[u] for u in group.members]
    for member in members:
        reason = skip_reason(member, context)
        if reason:
            return reason
    if len({r.summary_type for r in members}) != 1:
        return "TYPE_MISMATCH"
    if len({r.subject_id for r in members}) != 1:
        return "SUBJECT_MISMATCH"
    return None  # Semantic equivalence still requires independent validation.


@dataclass(frozen=True)
class GroupRejection:
    members: tuple[str, ...]
    code: str


@dataclass(frozen=True)
class MergeBatchPlan:
    plan_id: str
    contract_version: str
    policy_version: str
    scope_id: str
    input_fingerprint: str
    context_fingerprint: str
    input_stamps: tuple[InputStamp, ...]
    groups: tuple[PlannedGroup, ...]
    keep_uids: tuple[str, ...] = ()
    rejections: tuple[GroupRejection, ...] = ()


@dataclass(frozen=True)
class ValidationResult:
    plan: MergeBatchPlan
    accepted: tuple[PlannedGroup, ...]
    rejected: tuple[GroupRejection, ...]
    batch_error: str | None
    validation_version: str


@dataclass(frozen=True)
class ApplyReceipt:
    plan_id: str
    plan_fingerprint: str
    input_fingerprint: str
    output_fingerprint: str


@dataclass(frozen=True)
class MergeOutcome:
    records: tuple[L1Snapshot, ...]
    uid_map: tuple[tuple[str, str], ...]
    audit: tuple[GroupRejection, ...]
    merged_count: int
    status: str  # applied / unchanged / batch_fallback / already_applied
    errors: tuple[str, ...]
    receipt: ApplyReceipt | None = None


def check_plan_structure(records: Sequence[L1Snapshot], plan: MergeBatchPlan, context: MergeContext) -> None:
    """Fail the WHOLE batch on ownership/shape/staleness errors; no semantic pass."""
    _require(isinstance(plan, MergeBatchPlan), "INVALID_SCHEMA", "Expected MergeBatchPlan")
    current = batch_fingerprint(records)
    expected_context = context_fingerprint(context)
    _require(_text(context.scope_id), "UNKNOWN_SCOPE", "Trusted scope required")
    _require(all(r.scope_id == context.scope_id for r in records), "SCOPE_MISMATCH", "Unbound/mixed scope")
    _require(plan.contract_version == CONTRACT_VERSION, "VERSION_MISMATCH", "Unsupported contract version")
    _require(plan.policy_version == context.policy_version and plan.scope_id == context.scope_id,
             "PLAN_CONTEXT_MISMATCH", "Policy/scope differs")
    _require(plan.context_fingerprint == expected_context, "STALE_CONTEXT", "Context changed")
    _require(plan.input_fingerprint == current, "STALE_INPUT", "Input changed")
    _require(type(plan.input_stamps) is tuple and plan.input_stamps == input_stamps(records),
             "STALE_INPUT", "Per-record stamps differ")
    _require(_text(plan.plan_id), "INVALID_SCHEMA", "Missing plan ID")
    _require(type(plan.groups) is tuple and all(type(g) is PlannedGroup for g in plan.groups),
             "INVALID_SCHEMA", "Invalid group objects")
    _require(len(plan.groups) <= context.max_candidate_groups, "BUDGET_EXCEEDED", "Too many groups")
    by_uid = {r.uid: r for r in records}
    occupied: set[str] = set()
    for group in plan.groups:
        _require(type(group.members) is tuple and len(group.members) >= 2 and all(_text(u) for u in group.members),
                 "INVALID_SCHEMA", "Group needs at least two string UIDs")
        _require(len(set(group.members)) == len(group.members), "DUPLICATE_MEMBER", "Repeated group member")
        _require(all(u in by_uid for u in group.members), "UNKNOWN_UID", "Unknown group member")
        _require(not occupied.intersection(group.members), "OVERLAPPING_GROUPS", "Ambiguous ownership")
        occupied.update(group.members)
        _require(group.representative_uid in group.members, "INVALID_REPRESENTATIVE", "Representative is not a member")
        _require(_text(group.reason), "INVALID_SCHEMA", "Missing group reason")
        sources = tuple(sorted({u for member in group.members for u in by_uid[member].source_unit_uids}))
        _require(type(group.source_unit_uids) is tuple and group.source_unit_uids == sources,
                 "INVALID_SOURCES", "Sources must be the exact sorted member-source union")
    _require(type(plan.keep_uids) is tuple and all(_text(u) for u in plan.keep_uids), "INVALID_SCHEMA", "Invalid keep list")
    _require(len(set(plan.keep_uids)) == len(plan.keep_uids), "DUPLICATE_MEMBER", "Repeated keep UID")
    _require(all(u in by_uid for u in plan.keep_uids), "UNKNOWN_UID", "Unknown keep UID")
    _require(not occupied.intersection(plan.keep_uids), "OVERLAPPING_GROUPS", "Keep/group overlap")
    _require(type(plan.rejections) is tuple and all(type(g) is GroupRejection for g in plan.rejections),
             "INVALID_SCHEMA", "Invalid rejection objects")
    for rejected in plan.rejections:
        _require(type(rejected.members) is tuple and bool(rejected.members) and all(_text(u) for u in rejected.members)
                 and _text(rejected.code), "INVALID_SCHEMA", "Invalid rejection")
        _require(len(set(rejected.members)) == len(rejected.members), "DUPLICATE_MEMBER", "Repeated rejected member")
        _require(all(u in by_uid for u in rejected.members), "UNKNOWN_UID", "Unknown rejected member")
        _require(not occupied.intersection(rejected.members), "OVERLAPPING_GROUPS", "Rejected/group overlap")
        occupied.update(rejected.members)


def classify_retry(records: Sequence[L1Snapshot], plan: MergeBatchPlan, context: MergeContext,
                   receipt: ApplyReceipt | None = None) -> str:
    """Classify an in-memory retry; caller still must validate a fresh apply."""
    _require(plan.context_fingerprint == context_fingerprint(context), "STALE_CONTEXT", "Context changed")
    if receipt is None:
        _require(batch_fingerprint(records) == plan.input_fingerprint, "STALE_INPUT", "Expected original inputs")
        return "fresh"
    _require(isinstance(receipt, ApplyReceipt) and receipt.plan_id == plan.plan_id
             and receipt.plan_fingerprint == digest(asdict(plan))
             and receipt.input_fingerprint == plan.input_fingerprint,
             "INVALID_RECEIPT", "Receipt does not belong to this exact plan")
    current = batch_fingerprint(records)
    if current == receipt.output_fingerprint:
        return "already_applied"
    _require(current == plan.input_fingerprint, "STALE_INPUT", "Neither input nor receipted output")
    return "fresh"


class CandidateGenerator(Protocol):
    def generate(self, records: Sequence[L1Snapshot], context: MergeContext) -> list[CandidateGroup]: ...


class MergePolicy(Protocol):
    def plan(self, records: Sequence[L1Snapshot], candidates: Sequence[CandidateGroup], context: MergeContext) -> MergeBatchPlan: ...


class PlanValidator(Protocol):
    def validate(self, records: Sequence[L1Snapshot], plan: MergeBatchPlan, context: MergeContext) -> ValidationResult: ...


class MergeApplier(Protocol):
    def apply(self, records: Sequence[L1Snapshot], validated_plan: ValidationResult, context: MergeContext,
              receipt: ApplyReceipt | None = None) -> MergeOutcome: ...
