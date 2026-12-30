"""Question-only entity retrieval and independent scoring for the controlled v2 traces."""
import re
from collections import defaultdict
from itertools import zip_longest

CODE = re.compile(r"(?<![a-zA-Z0-9])[Rr]\d+(?![a-zA-Z0-9])")

def rank(index, docs, query, top, method, services):
    if method == "bm25":
        return [h.unit.uid for h in index.search(query, top_k=top)]
    keys = list(dict.fromkeys(k.upper() for k in CODE.findall(query)))
    names = [n+"服务" for n in services if n+"服务" in query]
    names += re.findall(r"[\w-]+项目", query)
    if not keys and not names:
        return rank(index,docs,query,top,"bm25",services)
    # Exact postings supplement BM25 even when a ticket was absent from the first K.
    hits = index.search(query,top_k=max(32,top))
    scores = {h.unit.uid:h.score for h in hits}
    buckets = defaultdict(list)
    for uid, text in docs.items():
        entities = set(k.upper() for k in CODE.findall(text))
        for key in keys or names:
            if (key in entities if keys else key in text):
                buckets[key].append(uid)
    def priority(uid):
        text=docs[uid]
        batch=int("B000" in query and "B000" in text)
        intent=int(("原因" in query and ("因" in text or "回访" in text)) or
                   ("初始" in query and ("初始" in text or "上线之初" in text)) or
                   ("变更后" in query and "变更" in text))
        return batch,intent,scores.get(uid,0)
    lists=[sorted(buckets[k],key=priority,reverse=True) for k in keys or names]
    ranked=[u for group in zip_longest(*lists) for u in group if u is not None]
    return list(dict.fromkeys(ranked+list(scores)))[:top]

def normalized(x):
    if x["correct"] is None:return None
    if x["correct"]:return True
    a=x["answer"];gold=x["gold"]
    if isinstance(a,str):a=a.strip()
    if type(gold) is int and isinstance(a,str) and re.fullmatch(r"[+\-−]?\d+\s*秒?",a):
        a=int(a.removesuffix("秒").replace("−","-"))
    if x["kind"]=="conflict":
        if isinstance(a,dict) and set(a)<= {"is_contradictory","reasons"}:
            a=a.get("is_contradictory")
        if type(a) is bool:a="是" if a else "否"
    if gold is None and isinstance(a,str) and a in ("未知","证据不足","null"):a=None
    return type(a) is type(gold) and a==gold

def sufficient(x):
    # Check visible fields, not merely whether the target UID appeared in the results.
    if not x["refs"]:return None
    for ref in x["refs"]:
        key,kind=ref.split(".")
        def contains(t):
            if key not in CODE.findall(t):return False
            if kind=="start":
                return bool(re.search(r"生产超时(?:设置)?为\d+秒|分别定为\d+秒",t))
            if kind=="audit":return bool(re.search(r"原因是.{4}",t))
            if not re.search(r"调整至\d+秒",t):return False
            if x["kind"]=="plan":return bool(re.search(r"计划改为\d+秒",t))
            if x["kind"] in ("cause","conflict"):return bool(re.search(r"因.{4}将",t))
            return True
        if not any(contains(t) for t in x["evidence"]):return False
    if x["kind"]=="conflict":
        return len({t for t in x["evidence"] if key in CODE.findall(t) and re.search(r"因.{4}将|原因是.{4}",t)})>=2
    return True

def metrics(xs,pairs=()):
    def pct(values):
        a=[v for v in values if v is not None]
        return round(100*sum(a)/len(a),2) if a else ""
    supported=[x for x in xs if sufficient(x) and x["correct"] is not None]
    return dict(norm_pct=pct(normalized(x) for x in xs),visible_pct=pct(sufficient(x) for x in xs),
                supported_n=len(supported),supported_strict_pct=pct(x["correct"] for x in supported),
                supported_norm_pct=pct(normalized(x) for x in supported),
                false_merge_pct=pct(y["merged"] for y in pairs if not y["gold"]),
                missed_merge_pct=pct(not y["merged"] for y in pairs if y["gold"]))
