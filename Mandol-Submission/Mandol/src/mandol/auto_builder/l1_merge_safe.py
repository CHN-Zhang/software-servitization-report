"""Zero-model, exact-text safe_v1 policy and immutable plan application.

Exact text is necessary, not sufficient: scope, verified subject and common
evidence/event identity must also agree. No paraphrase/containment inference.
"""
from __future__ import annotations

import copy
from dataclasses import asdict, replace
import json

from .l1_merge_contracts import (
    conflicting_metadata, CONTRACT_VERSION, ApplyReceipt, CandidateGroup, ContractError, GroupRejection,
    MergeBatchPlan, MergeContext, MergeOutcome, PlannedGroup, ValidationResult,
    batch_fingerprint, canonical_json, check_plan_structure, classify_retry,
    context_fingerprint, digest, group_skip_reason, input_stamps, skip_reason,
)

POLICY_VERSION = "safe_v1/1.0"
BINDING_KEY = "__l1_merge_adapter_v1__"


def _check_inputs(records, context):
    batch_fingerprint(records)
    context_fingerprint(context)
    if context.policy_version != POLICY_VERSION:
        raise ContractError("VERSION_MISMATCH", "Unsupported safe policy")
    if not context.scope_id:
        raise ContractError("UNKNOWN_SCOPE", "Explicit verified scope required")
    if any(r.scope_id != context.scope_id for r in records):
        raise ContractError("SCOPE_MISMATCH", "Missing/mixed source scope binding")


def semantic_reason(group, records, context):
    reason = group_skip_reason(group, records, context)
    if reason:
        return reason
    by_uid = {r.uid: r for r in records}
    members = [by_uid[u] for u in group.members]
    if len({r.content for r in members}) != 1:
        return "NO_COVERAGE"
    metadata = [json.loads(r.metadata_json) for r in members]
    if len({item.get("session_date") for item in metadata}) != 1:
        return "TIME_MISMATCH"
    # The event binding covers the whole fact-set, not just one named event.
    proofs = [item.get(BINDING_KEY, {}) for item in metadata]
    bindings = [entry for proof in proofs for entry in proof.get("source_bindings", [])]
    if conflicting_metadata(metadata + bindings):
        return "TIME_MISMATCH"
    identities = [proof.get("event_id") for proof in proofs]
    if any(entry.get("event_id") and entry.get("event_id") != proof.get("event_id")
           for proof in proofs for entry in proof.get("source_bindings", [])):
        return "TIME_MISMATCH"
    if all(isinstance(i, str) and i.strip() for i in identities) and len(set(identities)) == 1:
        return None
    # Re-extraction from precisely the same evidence in the same session is
    # safe without guessing whether identical prose describes distinct events.
    if any(identities):
        return "TIME_MISMATCH"
    if len({(r.session_id, tuple(sorted(set(r.source_unit_uids)))) for r in members}) == 1:
        return None
    return "SEMANTIC_UNCERTAIN"


class ExactCandidateGenerator:
    def generate(self, records, context):
        _check_inputs(records, context)
        buckets = {}
        for r in sorted(records, key=lambda r: r.uid):
            buckets.setdefault((r.summary_type, r.content), []).append(r.uid)
        groups = [CandidateGroup(tuple(ids)) for _, ids in sorted(buckets.items()) if len(ids) > 1]
        if len(groups) > context.max_candidate_groups:
            raise ContractError("BUDGET_EXCEEDED", "Candidate limit exceeded")
        return groups


class SafeMergePolicy:
    def plan(self, records, candidates, context):
        _check_inputs(records, context)
        by_uid = {r.uid: r for r in records}
        groups = []
        occupied = set()
        if len(candidates) > context.max_candidate_groups:
            raise ContractError("BUDGET_EXCEEDED", "Candidate limit exceeded")
        for candidate in candidates:
            if not isinstance(candidate, CandidateGroup) or type(candidate.members) is not tuple:
                raise ContractError("INVALID_SCHEMA", "Expected tuple candidate group")
            ids = candidate.members
            if len(ids) < 2 or any(not isinstance(u, str) or not u.strip() for u in ids):
                raise ContractError("INVALID_SCHEMA", "Invalid candidate members")
            if len(set(ids)) != len(ids):
                raise ContractError("DUPLICATE_MEMBER", "Repeated candidate UID")
            if any(u not in by_uid for u in ids):
                raise ContractError("UNKNOWN_UID", "Unknown proposed UID")
            if occupied.intersection(ids):
                raise ContractError("OVERLAPPING_GROUPS", "Cannot resolve overlapping proposals")
            occupied.update(ids)
            members = tuple(sorted(ids))
            representative = min(members, key=lambda u: (-len(by_uid[u].content), u))
            sources = tuple(sorted({s for u in members for s in by_uid[u].source_unit_uids}))
            groups.append(PlannedGroup(members, representative, sources, "exact_text_with_verified_identity"))
        groups = tuple(sorted(groups, key=lambda g: g.members))
        fingerprint = batch_fingerprint(records)
        ctx_hash = context_fingerprint(context)
        plan_id = digest({"input": fingerprint, "context": ctx_hash, "groups": [asdict(g) for g in groups]})
        return MergeBatchPlan(plan_id, CONTRACT_VERSION, POLICY_VERSION, context.scope_id,
                              fingerprint, ctx_hash, input_stamps(records), groups)


class SafePlanValidator:
    def validate(self, records, plan, context):
        try:
            _check_inputs(records, context)
            check_plan_structure(records, plan, context)
            accepted, rejected = [], list(plan.rejections)
            by_uid = {r.uid: r for r in records}
            mentioned = {u for g in plan.groups for u in g.members}
            mentioned.update(u for g in plan.rejections for u in g.members)
            for group in plan.groups:
                # Ownership and membership were checked above. Pass just the
                # disjoint group so semantic checks never rescan the batch.
                reason = semantic_reason(group, [by_uid[u] for u in group.members], context)
                if reason is None:
                    expected = min(group.members, key=lambda u: (-len(by_uid[u].content), u))
                    if group.representative_uid != expected:
                        reason = "NONDETERMINISTIC_REPRESENTATIVE"
                if reason:
                    rejected.append(GroupRejection(group.members, reason))
                else:
                    accepted.append(group)
            for r in sorted(records, key=lambda r: r.uid):
                if r.uid not in mentioned:
                    reason = skip_reason(r, context)
                    if reason:
                        rejected.append(GroupRejection((r.uid,), reason))
            return ValidationResult(plan, tuple(accepted), tuple(rejected), None, POLICY_VERSION)
        except ContractError as exc:
            return ValidationResult(plan, (), (), exc.code, POLICY_VERSION)


def fallback(records, code):
    ids = [r.uid for r in records]
    uid_map = tuple((u, u) for u in ids) if len(set(ids)) == len(ids) else ()
    return MergeOutcome(tuple(copy.deepcopy(records)), uid_map,
                        (GroupRejection(tuple(ids), code),), 0, "batch_fallback", (code,))


class SafeMergeApplier:
    def apply(self, records, validated_plan, context, receipt=None):
        try:
            _check_inputs(records, context)
            if not isinstance(validated_plan, ValidationResult) or validated_plan.validation_version != POLICY_VERSION:
                raise ContractError("INVALID_VALIDATION", "Untrusted validation result")
            plan = validated_plan.plan
            if validated_plan.batch_error:
                return fallback(records, validated_plan.batch_error)
            if plan.contract_version != CONTRACT_VERSION or plan.policy_version != context.policy_version or plan.scope_id != context.scope_id:
                raise ContractError("PLAN_CONTEXT_MISMATCH", "Changed plan version/scope")
            planned = set(plan.groups)
            if any(g not in planned for g in validated_plan.accepted):
                raise ContractError("INVALID_VALIDATION", "Accepted group not in plan")
            retry = classify_retry(records, plan, context, receipt)
            if retry == "already_applied":
                mapping = {s.uid: s.uid for s in plan.input_stamps}
                for g in validated_plan.accepted:
                    mapping.update((u, g.representative_uid) for u in g.members)
                return MergeOutcome(tuple(copy.deepcopy(records)), tuple(sorted(mapping.items())),
                                    validated_plan.rejected, 0, retry, (), receipt)
            # Recompute validation so fabricated accepted subsets cannot delete.
            actual = SafePlanValidator().validate(records, plan, context)
            if actual != validated_plan:
                raise ContractError("INVALID_VALIDATION", "Validation changed or was fabricated")
            if actual.batch_error:
                return fallback(records, actual.batch_error)
            replacements, removed = {}, set()
            mapping = {r.uid: r.uid for r in records}
            by_uid = {r.uid: r for r in records}
            for group in actual.accepted:
                rep = by_uid[group.representative_uid]
                metadata = json.loads(rep.metadata_json)
                history = metadata.setdefault("merge_history_v1", [])
                if not isinstance(history, list):
                    raise ContractError("INVALID_MERGE_METADATA", "Reserved merge history is not a list")
                entry = {"plan_id": plan.plan_id, "policy_version": plan.policy_version,
                         "members": sorted(group.members), "representative_uid": rep.uid,
                         "reason": group.reason,
                         "scope_id": context.scope_id, "subject_id": rep.subject_id,
                         "event_id": metadata.get(BINDING_KEY, {}).get("event_id"),
                         "source_unit_uids": list(group.source_unit_uids),
                         "source_sessions": {u: by_uid[u].session_id for u in sorted(group.members)},
                         "input_fingerprints": {u: by_uid[u].fingerprint for u in sorted(group.members)}}
                if not any(isinstance(h, dict) and h.get("plan_id") == plan.plan_id and h.get("members") == entry["members"] for h in history):
                    history.append(entry)
                replacements[rep.uid] = replace(rep, source_unit_uids=group.source_unit_uids,
                                                 metadata_json=canonical_json(metadata))
                removed.update(set(group.members) - {rep.uid})
                mapping.update((u, rep.uid) for u in group.members)
            output = tuple(copy.deepcopy(replacements.get(r.uid, r)) for r in sorted(records, key=lambda r: r.uid) if r.uid not in removed)
            receipt = ApplyReceipt(plan.plan_id, digest(asdict(plan)), plan.input_fingerprint, batch_fingerprint(output))
            return MergeOutcome(output, tuple(sorted(mapping.items())), actual.rejected, len(removed),
                                "applied" if removed else "unchanged", (), receipt)
        except ContractError as exc:
            return fallback(records, exc.code)
        except Exception:
            return fallback(records, "INTERNAL_ERROR")


def merge_safe(records, context, candidates=None):
    """Exception-protected pure pipeline. Budget is zero external model calls."""
    if not records:
        return MergeOutcome((), (), (), 0, "unchanged", ())
    try:
        candidates = ExactCandidateGenerator().generate(records, context) if candidates is None else candidates
        plan = SafeMergePolicy().plan(records, candidates, context)
        validated = SafePlanValidator().validate(records, plan, context)
        return SafeMergeApplier().apply(records, validated, context)
    except ContractError as exc:
        return fallback(records, exc.code)
    except Exception:
        return fallback(records, "INTERNAL_ERROR")
