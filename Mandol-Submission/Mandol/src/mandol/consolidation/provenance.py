"""Validate plugin provenance before the builder commits statistics or writes."""
from itertools import combinations

from ..auto_builder.l1_merge_extended import compatible


def validate_plugin_output(config, originals, result):
    """Infer missing mappings only when a unique surviving record covers a source."""
    inputs = {row.unit_uid: row for row in originals}
    outputs = {row.unit_uid: row for row in result.records}
    if not outputs.keys() <= inputs.keys():
        raise ValueError("Plugin returned an unknown UID")
    pairs = list(result.audit.get("uid_map") or ())
    mapping = dict(pairs)
    if len(mapping) != len(pairs) or not mapping.keys() <= inputs.keys():
        raise ValueError("Invalid plugin UID map")
    groups = {uid: [] for uid in outputs}
    for uid, row in inputs.items():
        if uid in outputs:
            if mapping.get(uid, uid) != uid:
                raise ValueError("Surviving UID was remapped")
            mapping[uid] = uid
        elif uid not in mapping:
            refs = set(row.source_unit_uids)
            matches = [key for key, out in outputs.items()
                       if refs and refs <= set(out.source_unit_uids)]
            if len(matches) != 1:
                raise ValueError("Missing or ambiguous plugin source mapping")
            mapping[uid] = matches[0]
        if mapping[uid] not in outputs:
            raise ValueError("Plugin target missing")
        groups[mapping[uid]].append(row)

    for uid, members in groups.items():
        expected = {ref for row in members for ref in row.source_unit_uids}
        if set(outputs[uid].source_unit_uids) != expected:
            raise ValueError("Plugin changed source coverage")
        if any(not compatible(a, b, config) for a, b in combinations(members, 2)):
            raise ValueError("Incompatible plugin merge")
    return sorted(mapping.items())
