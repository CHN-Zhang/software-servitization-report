import pytest
from mandol.auto_builder.hierarchical_builder import HierarchicalAutoBuilder, HierarchicalBuilderConfig, L1ExtractionResult
from mandol.auto_builder import l1_merge_extended as ext


def build(**opts):
    cfg = dict(dedup_strategy="adaptive_hybrid", merge_scope_id="p", merge_space_chars=100,
               merge_api_key="mock", merge_model="mock", merge_base_url="https://example.invalid",
               merge_source_bindings={k:dict(scope_id="p", subject_id="svc",event_id="release") for k in "abcdef"})
    return HierarchicalAutoBuilder(config=HierarchicalBuilderConfig(**{**cfg, **opts}))


def item(uid, text, session="s"):
    return L1ExtractionResult(session,"knowledge",text,uid,[uid],{})


def test_crossing_revisits_old_pair_and_holds_pressure(monkeypatch):
    monkeypatch.setattr(ext, "similarity", lambda a,b: .72)
    monkeypatch.setattr(ext, "_model_client", lambda cfg: __import__("contextlib").nullcontext(None))
    monkeypatch.setattr(ext, "_model_decision", lambda *args: True)
    builder = build()
    run = builder.merge_l1_result
    a,b = item("a","a"*10),item("b","b"*10)
    assert len(run([a,b]).records)==2
    c = item("c","1"*60)
    r=run([c])
    assert r.audit["full_scan"] and r.audit["model_calls"]==1 and r.audit["after_chars"]==70
    assert len(r.records)==2 and r.audit["next_pressure"]
    audit=run([b]).audit
    assert audit["threshold"]==.68 and not audit["full_scan"] and not audit["new_records"]
    assert len(run([item("a","other","other")]).records)==1
    builder.adaptive_window.reset("p","s")
    assert run([a]).audit["threshold"]==.82


def test_overflow_does_not_delete_conflicts():
    r=build(merge_space_chars=5).merge_l1_result([item("a","ttl=30"),item("b","ttl=40")])
    assert len(r.records)==2 and r.audit["overflow_chars"]==7


def test_release_and_retry():
    run=build().merge_l1_result
    r=run([item("a","x"*40),item("b","x"*40)])
    assert r.audit["crossed"] and not r.audit["next_pressure"]
    assert not run([item("c","1")]).audit["pressure"]
    run=build(merge_max_model_calls=0,merge_space_chars=10).merge_l1_result
    r=run([item("a","something similar"),item("b","something similar.")])
    assert not r.audit["scan_complete"] and len(r.records)==2
    assert run([item("c","1")]).audit["full_scan"]


def test_invalid_limits():
    with pytest.raises(ValueError):
        build(merge_pressure_ratio=.5)
    with pytest.raises(ValueError):
        build(merge_space_chars=0)

def test_window_isolation_and_immutable_input():
    builder = build()
    run = builder.merge_l1_result
    first = run([item("a","ttl=5")])
    first.records[0].content = "changed"
    with pytest.raises(ValueError, match="UID"):
        run([item("a","ttl=8")])
    r = run([item("b","ttl=5")])
    assert len(r.records)==1 and r.records[0].content=="ttl=5"
    assert dict(r.audit["uid_map"]) == {"a":"a", "b":"a"}
    assert not run([item("b","ttl=5")]).audit["comparisons"]
    assert build().merge_l1_result([item("c","ttl=8")]).audit["before_chars"]==5


@pytest.mark.parametrize("policy,victim", [("lru","a"), ("lfu","b")])
def test_cache_replacement_and_restore(tmp_path,policy,victim):
    opts=dict(merge_cache_db=str(tmp_path/"cache.db"),merge_space_chars=10,merge_cache_policy=policy)
    b=build(**opts)
    b.merge_l1_result([item("a","a=100"),item("b","b=200")])
    for uid in "aab":
        assert b.access_memory("s",uid)["layer"]=="L1"
    r=b.merge_l1_result([item("c","c=300")])
    assert r.audit["evicted"]==[victim] and not r.audit["merged_count"]
    b=build(**opts)
    assert b.archive_l2("s").source_l1_uids==[victim]
    assert b.archive_l2("s",budget=1) is None
    assert b.access_memory("s",victim,summary_only=True)["layer"]=="L2"
    assert b.access_memory("other",victim) is None
    hit=b.access_memory("s",victim)
    assert hit["promoted"] and hit["layer"]=="L2" and hit["after_chars"]==10
    assert b.access_memory("s",victim)["layer"]=="L1"


def test_oversize_and_alias(tmp_path):
    b=build(merge_cache_db=str(tmp_path/"cache.db"),merge_space_chars=10,merge_cache_summary_chars=8)
    r=b.merge_l1_result([item("a","A"*20),item("b","A"*20)])
    assert not r.records and r.audit["merged_count"]==1
    assert len(b.access_memory("s","b",summary_only=True)["summary"])==8
    read=b.access_memory("s","b")
    assert not read["promoted"] and read["record"].content=="A"*20
    assert read["record"].source_unit_uids==["a","b"]
    assert b.archive_l2("s","AAA")
    assert not b.merge_l1_result([item("b","A"*20)]).records


def test_rebuild_threshold_and_recovery(tmp_path):
    opts = dict(merge_cache_db=str(tmp_path/"tree.db"), merge_cache_policy="rebuild",
                merge_space_chars=20, merge_rebuild_ratio=.9)
    b = build(**opts)
    run = b.merge_l1_result
    assert not run([item("a","a=001"),item("b","b=002")]).audit["rebuilt"]
    b.access_memory("s","a")
    r = run([item("c","c=000003")])
    assert r.audit["rebuilt"] and r.audit["evicted"]==["b"]
    assert r.audit["after_chars"]==13 and not r.audit["next_pressure"]
    assert r.audit["rebuild_candidates"]==3
    assert not run([item("d","d=4")]).audit["rebuilt"]
    b = build(**opts)
    assert b.access_memory("s","b",summary_only=True)["layer"]=="L2"
    read=b.access_memory("s","b")
    assert read["promoted"] and read["rebuilt"] and read["after_chars"]<=13
    assert b.access_memory("s","b")["layer"]=="L1"
    assert b.access_memory("other","a") is None


def test_rebuild_can_restore_cold_without_request(tmp_path):
    b=build(merge_cache_db=str(tmp_path/"all.db"), merge_cache_policy="rebuild",
            merge_space_chars=10)
    run=b.merge_l1_result
    run([item("a","a=1")])
    for _ in range(4):
        b.access_memory("s","a")
    assert run([item("b","b=000002")]).audit["evicted"]==["b"]
    fill=b.access_memory("s","b")
    assert fill["promoted"] and fill["evicted"]==["a"]
    assert fill["after_chars"]==8
    assert not b.access_memory("s","b")["rebuilt"]
    r=run([item("c","c3")])
    assert r.audit["restored"]==["a"] and r.audit["evicted"]==["b"]
    assert {x.unit_uid for x in r.records}=={"a","c"}
    assert b.archive_l2("s").source_l1_uids==["b"]
    assert b.access_memory("s","a")["record"].content=="a=1"
    assert not b.access_memory("s","b",summary_only=True)["evicted"]


def test_rebuild_invalid_and_oversized(tmp_path):
    opts=dict(merge_cache_db=str(tmp_path/"limit.db"), merge_cache_policy="rebuild",
              merge_space_chars=10)
    with pytest.raises(ValueError):
        build(**opts,merge_rebuild_ratio=.7)
    b=build(**opts)
    r=b.merge_l1_result([item("a","A"*12),item("b","B"*4)])
    assert r.audit["evicted"]==["a"] and r.audit["after_chars"]==4
    assert not b.access_memory("s","a")["promoted"]


@pytest.mark.parametrize("cap", [3072, 8192, 12000])
def test_rebuild_override(tmp_path, cap):
    builder = build(merge_space_chars=4096, merge_cache_policy="rebuild",
                    merge_cache_db=str(tmp_path/"override.db"), merge_rebuild_space_chars=cap)
    first = builder.merge_l1_result([item("a", "1" * (cap // 2))])
    assert first.audit["space_chars"] == cap
    assert not first.audit["pressure"]
    full = builder.merge_l1_result([item("b", "2" * (cap // 2))])
    assert full.audit["rebuilt"] and full.audit["after_chars"] == cap // 2
    read = builder.access_memory("s", "a")
    assert read["promoted"] and read["rebuilt"] and read["after_chars"] == cap // 2


def test_rebuild_override_is_scoped(tmp_path):
    for policy in ("lru", "lfu"):
        b = build(merge_cache_policy=policy, merge_cache_db=str(tmp_path/(policy+".db")),
                  merge_space_chars=100, merge_rebuild_space_chars=20)
        assert b.merge_l1_result([item("a","1"*30)]).audit["space_chars"] == 100
    for bad in (0, -1, True, 1.5):
        with pytest.raises(ValueError, match="merge_rebuild_space_chars"):
            build(merge_rebuild_space_chars=bad)
