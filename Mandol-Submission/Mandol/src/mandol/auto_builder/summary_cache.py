"""Persistent hot-window checkpoints and separately addressable L2 archive entries."""
import json
import math
import re
import sqlite3
from contextlib import closing
from dataclasses import asdict


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def abstract(text, limit):
    # Explicit omission marker: this excerpt is a retrieval aid, not a new fact.
    if len(text) <= limit:
        return text
    sentences = re.findall(r"[^。！？!?\n]+[。！？!?\n]*", text)
    # Extract complete high-information sentences first, in original order.
    def relevance(i):
        line = sentences[i]
        return (bool(re.search(r"决定|结论|计划|变更|取消|禁止|失败|原因|冲突|decision|must",line,re.I)),
                bool(re.search(r"\d",line)), i)
    selected = []
    remaining = limit
    for i in sorted(range(len(sentences)), key=relevance, reverse=True):
        cost = len(sentences[i]) + (3 if selected else 0)
        if cost <= remaining:
            selected.append(i)
            remaining -= cost
    if selected:
        return "[…]".join(sentences[i] for i in sorted(selected))
    head = (limit - 3) // 2
    return text[:head] + "[…]" + text[-(limit - 3 - head):]


class SummaryCache:
    def __init__(self, config):
        self.cfg = config
        self.path = config.merge_cache_db
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS mandol_window(
                    scope TEXT, session TEXT, revision INTEGER, state TEXT,
                    PRIMARY KEY(scope,session));
                CREATE TABLE IF NOT EXISTS mandol_cold(
                    scope TEXT, session TEXT, uid TEXT, summary TEXT, record TEXT, stamp INTEGER,
                    PRIMARY KEY(scope,session,uid));
                CREATE INDEX IF NOT EXISTS mandol_recent ON mandol_cold(scope,session,stamp DESC);
            """)

    def load(self, key):
        from .hierarchical_builder import L1ExtractionResult
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT revision,state FROM mandol_window WHERE scope=? AND session=?",key).fetchone()
        if not row:
            return ([], {}, False, False, {}), {}, 0, 0
        revision, raw = row
        hot, aliases, active, retry, seen, stats, clock = json.loads(raw)
        state = ([L1ExtractionResult(**x) for x in hot], aliases, active, retry,
                 {k:bytes.fromhex(v) for k,v in seen.items()})
        return state, stats, clock, revision

    def save(self, key, state, stats, clock, revision, touches, promote=None, *, reading=False):
        hot, aliases, active, retry, seen = state
        limit = self.cfg.effective_merge_space_chars
        used = sum(len(r.content) for r in hot)
        for uid in touches:
            clock += 1
            stats.setdefault(uid, [0,0])[0] = clock
        restored = []
        policy = self.cfg.merge_cache_policy
        rebuild = policy == "rebuild" and used >= limit*self.cfg.merge_rebuild_ratio and (
            used > limit or promote is not None or (touches and not reading))
        scanned = 0
        if rebuild:
            kept, evicted, restored, scanned = self._rebuild(key, hot, stats, clock, promote)
            used = sum(len(r.content) for r in kept)
        elif policy == "rebuild":
            kept, evicted = hot, {}
        else:
            admitted = set(touches)
            ranked = sorted(hot, key=lambda r: (
                len(r.content) <= limit, r.unit_uid == promote, r.unit_uid in admitted,
                stats[r.unit_uid][1] if self.cfg.merge_cache_policy == "lfu" else 0,
                stats[r.unit_uid][0]))
            evicted = {}
            for r in ranked:
                if used <= limit:
                    break
                evicted[r.unit_uid] = r
                used -= len(r.content)
            kept = [r for r in hot if r.unit_uid not in evicted]
        if rebuild and used <= limit*self.cfg.merge_release_ratio:
            active = False
        active = active and used >= limit*self.cfg.merge_release_ratio
        snapshot = encode([[asdict(r) for r in kept],aliases,active,retry,
                           {k:v.hex() for k,v in seen.items()},stats,clock+len(evicted)])
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT revision FROM mandol_window WHERE scope=? AND session=?",key).fetchone()
            if (current[0] if current else 0) != revision:
                raise RuntimeError("Concurrent window update; retry with a fresh snapshot")
            db.executemany("DELETE FROM mandol_cold WHERE scope=? AND session=? AND uid=?",
                           [(*key,uid) for uid in restored + ([promote] if promote else [])])
            for uid,r in evicted.items():
                clock += 1
                db.execute("INSERT OR REPLACE INTO mandol_cold VALUES(?,?,?,?,?,?)",
                           (*key,uid,abstract(r.content,self.cfg.merge_cache_summary_chars),encode(asdict(r)),clock))
            db.execute("INSERT OR REPLACE INTO mandol_window VALUES(?,?,?,?)", (*key,revision+1,snapshot))
        details = dict(rebuilt=bool(rebuild), rebuild_candidates=scanned, restored=restored,
                       archived_chars=sum(len(r.content) for r in evicted.values()))
        return kept, list(evicted), used, active, details

    def _rebuild(self, key, hot, stats, clock, promote):
        """Select a new working set from both tiers. The write transaction checks revision."""
        from .hierarchical_builder import L1ExtractionResult
        limit = self.cfg.effective_merge_space_chars
        target = max(1, int(limit*self.cfg.merge_release_ratio))
        pool = {r.unit_uid:r for r in hot}
        lengths = {uid:len(r.content) for uid,r in pool.items()}
        # Decode one cold record at a time; do not retain all historical text in RAM.
        with closing(sqlite3.connect(self.path)) as db:
            for uid, raw in db.execute("SELECT uid,record FROM mandol_cold WHERE scope=? AND session=?",key):
                if uid not in pool:
                    lengths[uid] = len(json.loads(raw)["content"])
        def rank(uid):
            stamp, hits = stats[uid]
            age = max(0, clock-stamp)
            score = (1 + math.log2(1+hits)) / (1 + age / 32)
            return (uid == promote, score, stamp, uid)
        chosen = set()
        remaining = target
        for uid in sorted(lengths, key=rank, reverse=True):
            size = lengths[uid]
            # One individually large, requested item can exceed the target, never the cap.
            if size <= remaining or (not chosen and size <= limit):
                chosen.add(uid)
                remaining = max(0, remaining-size)
        evicted = {r.unit_uid:r for r in hot if r.unit_uid not in chosen}
        restored = sorted(chosen.difference(pool))
        if restored:
            with closing(sqlite3.connect(self.path)) as db:
                for uid in restored:
                    row = db.execute("SELECT record FROM mandol_cold WHERE scope=? AND session=? AND uid=?",
                                     (*key, uid)).fetchone()
                    if not row:
                        raise RuntimeError("Concurrent promotion; retry with a fresh snapshot")
                    pool[uid] = L1ExtractionResult(**json.loads(row[0]))
        kept = sorted((pool[u] for u in chosen), key=lambda r:(stats[r.unit_uid][0],r.unit_uid))
        return kept, evicted, restored, len(lengths)

    def lookup(self, key, uid, summary_only=False):
        from .hierarchical_builder import L1ExtractionResult
        state, stats, clock, rev = self.load(key)
        hot, aliases, active, retry, seen = state
        target = aliases.get(uid)
        if not target:
            return None
        item = next((r for r in hot if r.unit_uid == target),None)
        hit = item is not None
        if not hit:
            with closing(sqlite3.connect(self.path)) as db:
                column = "summary" if summary_only else "record"
                row = db.execute(f"SELECT {column} FROM mandol_cold WHERE scope=? AND session=? AND uid=?",
                                 (*key,target)).fetchone()
            if not row:
                raise RuntimeError("Missing archive entry or concurrent promotion; reload session")
            if summary_only:
                return dict(layer="L2", uid=target, summary=row[0], evicted=[])
            item = L1ExtractionResult(**json.loads(row[0]))
        if summary_only:
            return dict(layer="L1",uid=target,summary=abstract(item.content,self.cfg.merge_cache_summary_chars),evicted=[])
        stats[target][1] += 1
        promote = not hit and len(item.content) <= self.cfg.effective_merge_space_chars
        if promote:
            hot.append(item)
        kept, victims, used, _, details = self.save(key,state,stats,clock,rev,[target],target if promote else None, reading=True)
        return dict(layer="L1" if hit else "L2", uid=target, record=item, promoted=promote,
                    evicted=victims, after_chars=used, **details)

    def summaries(self, key, query="", budget=512):
        from .hierarchical_builder import L2AggregationResult
        import hashlib
        if type(budget) is not int or budget < 1:
            raise ValueError("budget must be a positive character count")
        lines, ids = [], []
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute("""SELECT uid,summary FROM mandol_cold WHERE scope=? AND session=?
                AND instr(summary,?)>0 ORDER BY stamp DESC,uid""", (*key,query))
            for uid,summary in rows:
                line = encode([uid,summary])
                if len(line) > budget:
                    continue
                lines.append(line)
                ids.append(uid)
                budget -= len(line)+1
                if budget <= 0:
                    break
        if not ids:
            return None
        text = "\n".join(lines)
        digest = hashlib.sha256(encode([key,text]).encode()).hexdigest()
        return L2AggregationResult(key[1], text, "archive_"+digest, ids,
                                   {"kind":"archive_excerpts","scope":key[0]})
