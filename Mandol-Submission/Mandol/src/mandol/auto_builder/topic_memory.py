"""Incremental topic projections over an append-only SQLite evidence log."""
from contextlib import closing
from dataclasses import replace
from datetime import date
import json
import sqlite3

from .atomic_memory import claim_key, encode, to_fact, topic, uid, validate
from .fact_relation_v1 import EvidenceRef
from ..consolidation.relations import plan_pair
from ..consolidation.versions import QueryContext, QueryMode, VersionManager


class TopicMemory:
    def __init__(self, path, scope):
        self.path, self.scope = path, scope
        with closing(self._open()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS atomic_sources(
                    scope TEXT, source TEXT, body TEXT NOT NULL, PRIMARY KEY(scope,source));
                CREATE TABLE IF NOT EXISTS atomic_events(
                    scope TEXT, topic TEXT, id TEXT, observation TEXT, evidence TEXT, l1 TEXT,
                    PRIMARY KEY(scope,topic,id));
            """)

    def _open(self):
        return sqlite3.connect(self.path, timeout=30)

    def ingest(self, records, day=None, *, related=0):
        """A batch is all-or-nothing. Rebuild only topics touched by this batch."""
        touched = set()
        with closing(self._open()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for record in records:
                item, refs = validate(record, self.scope)
                if item["status"] == "unresolved":
                    continue
                key = encode(topic(item))
                touched.add(key)
                for ref in refs:
                    source = ref.source_uid
                    body = record._sources[source]
                    db.execute("INSERT OR IGNORE INTO atomic_sources VALUES (?,?,?)",
                               (self.scope, source, body))
                    if db.execute("SELECT body FROM atomic_sources WHERE scope=? AND source=?",
                                  (self.scope, source)).fetchone()[0] != body:
                        raise ValueError("source UID reused with changed content")
                    evidence = encode(vars(ref))
                    event = uid(item, evidence)
                    db.execute("INSERT OR IGNORE INTO atomic_events VALUES (?,?,?,?,?,?)",
                               (self.scope, key, event, encode(item), evidence, record.unit_uid))
            topics = [self._project(db, key, day) for key in sorted(touched)]
            if related and touched:
                # Only expand within this scope and environment, sharing a subject or attribute.
                anchors = [json.loads(key) for key in touched]
                candidates = db.execute("""SELECT topic FROM atomic_events WHERE scope=?
                                         GROUP BY topic ORDER BY MAX(rowid) DESC""", (self.scope,))
                for (key,) in candidates:
                    if key in touched:
                        continue
                    subject, attr, env = json.loads(key)
                    if env and any(env == e and (subject == s or attr == a) for s, a, e in anchors):
                        view = self._project(db, key, day)
                        if view["current"]:
                            topics.append(dict(view, related=True))
                            related -= 1
                            if not related:
                                break
            return topics

    def query(self, subject, attribute, environment=None, *, as_of=None):
        with closing(self._open()) as db, db:
            db.execute("BEGIN")
            return self._project(db, encode([subject, attribute, environment]), as_of)

    def _project(self, db, key, day):
        day = day or date.today().isoformat()
        if date.fromisoformat(day).isoformat() != day:
            raise ValueError("expected ISO day")
        rows = db.execute("""SELECT observation,evidence,l1 FROM atomic_events
                             WHERE scope=? AND topic=? ORDER BY id""", (self.scope, key))
        sources, entries, pending, dated = {}, {}, [], []
        for raw, evidence, l1 in rows:
            item, ref = json.loads(raw), EvidenceRef(**json.loads(evidence))
            if ref.source_uid not in sources:
                sources[ref.source_uid] = db.execute(
                    "SELECT body FROM atomic_sources WHERE scope=? AND source=?",
                    (self.scope, ref.source_uid)).fetchone()[0]
            if not ref.verify(sources):
                raise ValueError("stale evidence")
            identity = uid(self.scope, claim_key(item))
            entry = entries.setdefault(identity, {
                "id": identity, "value": item["value"], "day": item["day"], "status": item["status"],
                "old": item["old"], "update": item["update"], "observed": item["observed"],
                "reasons": [], "evidence": [], "l1": []})
            for field, value in (("evidence", json.loads(evidence)), ("l1", l1), ("reasons", item["reason"])):
                if value and value not in entry[field]:
                    entry[field].append(value)
            if item["observed"] and (not entry["observed"] or item["observed"] < entry["observed"]):
                entry["observed"] = item["observed"]

        subject, attr, env = json.loads(key)
        ordered = sorted(entries.values(), key=lambda e: (e["day"] or "9999-12-31", e["id"]))
        active, links = {}, []
        batch_day, predecessors = None, ()
        for entry in ordered:
            if entry["status"] != "asserted" or not entry["day"]:
                pending.append(entry)
                continue
            info = dict(entry, scope=self.scope, subject=subject, attribute=attr, environment=env)
            fact = to_fact(entry["id"], info, [EvidenceRef(**r) for r in entry["evidence"]])
            if batch_day != fact.valid_from:
                batch_day = fact.valid_from
                predecessors = tuple(active.values())
            if entry["update"]:
                # Resolve a unique predecessor; never choose arbitrarily among conflicts.
                prior = [f for f in predecessors if not entry["old"] or f.value == entry["old"]]
                if len(prior) == 1:
                    old = prior[0]
                    proposed = replace(fact, replaces_fact_id=old.fact_id)
                    plan = plan_pair(proposed, old, sources)
                    if plan.action == "version":
                        fact = proposed
                        links.append({"from": old.fact_id, "to": fact.fact_id, "day": fact.valid_from})
                        active.pop(old.fact_id, None)
                if not fact.replaces_fact_id:
                    entry["unresolved_update"] = True
            active[fact.fact_id] = fact
            dated.append(fact)

        manager = VersionManager(dated, sources)
        context = QueryContext(self.scope, subject, "config_value", attr, QueryMode.AS_OF, day, env)
        current = [entries[f.fact_id] for f in manager.query(context).facts]
        values = sorted({e["value"] for e in current})
        return {"subject": subject, "attribute": attr, "environment": env, "as_of": day,
                "state": "conflict" if len(values) > 1 else "known" if values else "unknown",
                "values": values, "current": current, "history": [entries[f.fact_id] for f in dated],
                "pending": pending, "updates": links}


def aggregate(builder, records, sample, narrative=None):
    from .hierarchical_builder import L2AggregationResult
    topics = builder.topic_memory.ingest(
        records, builder.config.fact_as_of,
        related=builder.config.fact_l2_related if builder.config.fact_l2_insights else 0)
    unresolved = [r.unit_uid for r in records if r.metadata["observation"]["status"] == "unresolved"]
    payload = {"schema": "topics_v2", "scope": builder.config.merge_scope_id,
               "topics": topics, "unresolved_l1": unresolved}
    if builder.config.fact_l2_insights:
        from .l2_insights import interpret
        payload["insights"], payload["insight_audit"] = interpret(builder, topics)
    if narrative:
        payload["narrative_summary"] = narrative.content
    source_ids = dict.fromkeys(r.unit_uid for r in records)
    for t in topics:
        for entry in t["history"] + t["pending"]:
            source_ids.update(dict.fromkeys(entry["l1"]))
    if narrative:
        source_ids.update(dict.fromkeys(narrative.source_l1_uids))
    content = encode(payload)
    return L2AggregationResult(sample, content, "topics_" + uid(sample, content, list(source_ids)),
                               list(source_ids), {"scope": payload["scope"], "snapshot": True}, True)


def retrieval_text(payload):
    # Keep historical, proposed and unresolved values out of the current-state index.
    lines = [f'{t["subject"]} {t["environment"] or ""} {t["attribute"]} '
             f'as of {t["as_of"]} {t["state"]} {" | ".join(t["values"])}'
             for t in payload["topics"]]
    return "\n".join(lines) or "No confirmed facts"

