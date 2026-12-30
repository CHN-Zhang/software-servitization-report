"""Check compatibility against pre-optimization safe_v1 receipts."""
from dataclasses import asdict, replace

from mandol.auto_builder import L1ExtractionResult
from mandol.auto_builder.l1_merge_adapter import merge_l1_records
from mandol.auto_builder.l1_merge_contracts import digest, snapshot_l1


def test_snapshot_cache_is_local_and_not_serialized():
    row = L1ExtractionResult("s", "knowledge", "before", "id", ["source"])
    snap = snapshot_l1(row, scope_id="tenant")
    old = asdict(snap)
    assert snap.fingerprint == digest(old)
    changed = replace(snap, content="after")
    assert changed.fingerprint == digest(asdict(changed)) != snap.fingerprint
    assert changed.content_hash != snap.content_hash
    assert asdict(snap) == old


def test_nested_output_is_detached():
    row = L1ExtractionResult("s", "knowledge", "copy", "id", ["source"],
                             {"extraction_style": "default", "tags": [{"tag": "v1"}]})
    output, audit = merge_l1_records([row], scope_id="tenant", source_bindings={
        "source": dict(scope_id="tenant", subject_id="person")})
    assert audit["status"] == "unchanged"
    output[0].metadata["tags"][0]["tag"] = "changed"
    output[0].source_unit_uids.append("extra")
    assert row.metadata["tags"] == [{"tag": "v1"}]
    assert row.source_unit_uids == ["source"]


def test_day2_receipt_unchanged():
    # Frozen day2_scale input. Keep stable even if the benchmark changes.
    rows, bindings = [], {}
    for i in range(1000):
        event = i - 1 if i % 10 in (1, 3) else i
        text = f"Build {event} passed its release checks."
        source = f"source-{i}"
        bindings[source] = dict(scope_id="demo", subject_id="release", event_id=str(event))
        rows.append(L1ExtractionResult(
            f"l1-{i}", "knowledge", text.upper() if i % 10 == 3 else text,
            f"session-{i}", [source], {"extraction_style": "default"}))
    output, audit = merge_l1_records(rows, scope_id="demo", source_bindings=bindings)
    assert len(output) == 900
    assert audit["receipt"] == {
        "input_fingerprint": "7f45403dbbcab57dcbe388fcdaa1f01e4c95c8c72f16649635918b7819adaf7d",
        "output_fingerprint": "b80713ece204d7f42ea4f3fc00798dfd17ea5e5d1fab6847d88ef18d33b3e17f",
        "plan_fingerprint": "aac6b412cf35e79a4df15f03ef4088d9b7aefa8c4d1dea17a0c4f25b54fee766",
        "plan_id": "a143d71d5cfde136bb124e680eecce16a777e98c5e87825a3a1d2c4176ae7261",
    }
