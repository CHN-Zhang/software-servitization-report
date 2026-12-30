"""Adaptive Hybrid over an in-memory L1 conversation, isolated per builder."""
import copy
import hashlib
from dataclasses import replace
from threading import RLock

from .l1_merge_contracts import MergeResult
from .l1_merge_extended import GradedMergeStrategy, LEVELS


class ConversationWindow:
    def __init__(self):
        self.lock = RLock()
        self.sessions = {}

    def reset(self, scope, session):
        with self.lock:
            self.sessions.pop((scope, session), None)


class AdaptiveHybrid:
    name = "adaptive_hybrid"

    def merge(self, builder, records, custom_prompt=None):
        if not records:
            return MergeResult([], {"uid_map": []})
        config = builder.config
        sessions = {r.session_id for r in records}
        if len(sessions) != 1 or not config.merge_scope_id or not records[0].session_id:
            raise ValueError("adaptive_hybrid requires a scope and one session per batch")
        key = (config.merge_scope_id, records[0].session_id)
        window = builder.adaptive_window
        with window.lock:
            cache = builder.summary_cache
            if cache:
                state, stats, clock, revision = cache.load(key)
                previous, prior, active, retry, seen = state
            else:
                previous, prior, active, retry, seen = window.sessions.get(key, ([], {}, False, False, {}))
            signatures = seen.copy()
            for record in records:
                signature = hashlib.sha256(repr((record.summary_type, record.content)).encode()).digest()
                if signatures.setdefault(record.unit_uid, signature) != signature:
                    raise ValueError("A conversation UID was reused with different content")
            # A repeated UID denotes the same observation, including after a merge.
            fresh = [r for r in records if r.unit_uid not in prior]
            batch = previous + fresh
            limit = config.effective_merge_space_chars
            before = sum(len(r.content) for r in batch)
            ratio = before / limit
            pressure = ratio >= (config.merge_release_ratio if active else config.merge_pressure_ratio)
            crossed = pressure and not active
            full = crossed or retry
            base = config.merge_similarity_threshold
            if base is None:
                base = LEVELS[config.merge_aggressiveness]
            threshold = min(base, LEVELS["aggressive"]) if pressure else base
            opts = replace(config, merge_cache_db=None, dedup_strategy="hybrid", merge_similarity_threshold=threshold)
            result = GradedMergeStrategy("hybrid").merge_result(
                opts, batch, custom_prompt, settled=() if full else set(prior))
            audit = dict(result.audit)
            mapping = dict(audit["uid_map"])
            aliases = {uid: mapping.get(target, target) for uid, target in prior.items()}
            aliases.update(mapping)
            after = sum(len(r.content) for r in result.records)
            incomplete = bool(audit["errors"])
            next_active = pressure and after >= limit * config.merge_release_ratio
            audit.update(uid_map=list(aliases.items()), space_chars=limit, before_chars=before,
                         after_chars=after, freed_chars=before-after, overflow_chars=max(0, after-limit),
                         pressure=pressure, next_pressure=next_active, threshold=threshold,
                         crossed=crossed, full_scan=full, scan_complete=not incomplete,
                         window_input_count=len(batch), new_records=len(fresh))
            if cache:
                touches = list(dict.fromkeys(mapping[r.unit_uid] for r in fresh))
                for uid, target in mapping.items():
                    if uid != target and uid in stats:
                        stamp, hits = stats.pop(uid)
                        dest = stats.setdefault(target, [0,0])
                        dest[0] = max(dest[0],stamp)
                        dest[1] += hits
                state = (result.records, aliases, next_active, incomplete, signatures)
                kept, victims, used, active, details = cache.save(key,state,stats,clock,revision,touches)
                audit.update(evicted=victims, cache_policy=config.merge_cache_policy,
                             pre_eviction_chars=after, **details,
                             after_chars=used, freed_chars=before-used, overflow_chars=0,
                             next_pressure=active)
                return MergeResult(kept, audit)
            window.sessions[key] = (copy.deepcopy(result.records), aliases, next_active, incomplete, signatures)
            return MergeResult(result.records, audit)
