"""Trusted-source binding and lossless L1 dataclass adapter for safe_v1."""
import copy
from dataclasses import asdict, replace
import json

from .l1_merge_contracts import ContractError, MergeContext, snapshot_l1, canonical_json
from .l1_merge_safe import BINDING_KEY, merge_safe


def merge_l1_records(records, *, scope_id, source_bindings, extraction_style="default", max_candidate_groups=1000):
    """Bindings are caller-owned L0 UID -> {scope_id, subject_id, event_id?}.

    Caller must validate them against its own authorization/identity system.
    They are never inferred from model text or the conversation owner.
    """
    originals = list(records)
    try:
        ids = [r.unit_uid for r in originals]
        if len(set(ids)) != len(ids):
            raise ContractError("DUPLICATE_INPUT_UID", "Duplicate original UID")
        snapshots = []
        for r in originals:
            if BINDING_KEY in r.metadata:
                raise ContractError("INVALID_MERGE_METADATA", "Reserved adapter metadata already exists")
            bindings = [source_bindings.get(u, {}) for u in r.source_unit_uids]
            scopes = {b.get("scope_id") for b in bindings}
            bound_scope = next(iter(scopes)) if len(scopes) == 1 else None
            subjects = {b.get("subject_id") for b in bindings}
            subject = next(iter(subjects)) if len(subjects) == 1 else None
            events = {b.get("event_id") for b in bindings}
            event = next(iter(events)) if len(events) == 1 else None
            # Private proof participates in the input hash but is removed when
            # restoring product objects; original metadata is never overwritten.
            # Only the outer map changes; snapshot_l1 immediately serializes
            # nested fields to an immutable canonical JSON string.
            metadata = r.metadata.copy() if type(r.metadata) is dict else copy.deepcopy(r.metadata)
            metadata[BINDING_KEY] = {"event_id": event, "source_bindings": bindings}
            snapshot = snapshot_l1(replace(r, metadata=metadata), scope_id=bound_scope, subject_id=subject)
            snapshots.append(snapshot)
        context = MergeContext(scope_id, extraction_style=extraction_style, max_candidate_groups=max_candidate_groups)
        outcome = merge_safe(snapshots, context)
        # Avoid recursively converting every snapshot just to discard it.
        audit = asdict(replace(outcome, records=()))
        audit.pop("records")
        audit = json.loads(canonical_json(audit))
        if outcome.status == "batch_fallback":
            return copy.deepcopy(originals), audit
        by_uid = {r.unit_uid: r for r in originals}
        restored = []
        for s in outcome.records:
            metadata = json.loads(s.metadata_json)
            metadata.pop(BINDING_KEY, None)
            restored.append(replace(by_uid[s.uid], content=s.content,
                                    source_unit_uids=list(s.source_unit_uids), metadata=metadata))
        return restored, audit
    except Exception as exc:
        code = exc.code if isinstance(exc, ContractError) else "INVALID_INPUT"
        # deepcopy works for actual L1 objects. Never edit or delete originals
        # even if an unsupported metadata object cannot be copied.
        try:
            preserved = copy.deepcopy(originals)
        except Exception:
            preserved = list(originals)
        return preserved, {"status": "batch_fallback", "merged_count": 0, "uid_map": [],
                           "errors": [code], "audit": [], "receipt": None}
