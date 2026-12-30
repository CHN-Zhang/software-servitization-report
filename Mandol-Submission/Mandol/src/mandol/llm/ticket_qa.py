"""Optional reader for Chinese operations tickets with a single categorical cause.

Only use on records where different cause labels are mutually exclusive.
None means delegate to the usual QA model, never an assertion of missing data.
"""
import re
from typing import Optional, Sequence, Union


_ID = r"[A-Za-z]+-?[0-9]+"
_HEADER = re.compile(rf"(?:批次[A-Za-z0-9-]+)?工单({_ID})(.*)")
_SERVICE = r"([\u4e00-\u9fffA-Za-z_-][\u4e00-\u9fffA-Za-z0-9_-]{0,31}服务)"
_TIME = r"([0-9]{1,10})(分钟|毫秒|秒)"
_INITIAL = re.compile(
    _SERVICE + r"(?:初始记录|上线之初)[，,]"
    r"(?:生产超时(?:设置)?为|(生产侧与测试侧的超时时长按顺序分别定为))"
    + _TIME + r"(?(2)和[0-9]+(?:分钟|毫秒|秒)|(?:[，,](?:预发|测试)超时(?:设置)?为[0-9]+(?:分钟|毫秒|秒))?)。?"
)
_CAUSE = r"((?!(?:未知|不明|待确认))[\u4e00-\u9fff]{2,12}(?<!未)(?<!没有)(?<!不))"
_CHANGE = re.compile(
    _SERVICE + r"变更[，,]因" + _CAUSE + r"将生产超时(?:调整至|改为)" + _TIME
    + r"(?:。计划改为" + _TIME + r"[，,]尚未执行)?。?"
)
_AUDIT = re.compile(r"的?回访记录确认生产变更原因是" + _CAUSE + r"(?:[，,]后续继续观察)?。?")
_FIELDS = {"初始值": "initial", "变更后": "current", "计划值": "plan"}
_OPERAND = r"(初始值|变更后|计划值)"
_MS = {"毫秒": 1, "秒": 1000, "分钟": 60000}


def _read(ticket, evidence):
    values = {}
    reasons = []
    services = set()
    seen = set()
    for text in evidence:
        line = re.sub(r"\s+", "", text)
        if ticket not in re.findall(_ID, line):
            continue
        header = _HEADER.fullmatch(line)
        if not header or header[1] != ticket or line.count("工单") != 1:
            return None
        body = header[2]
        if body in seen:
            continue
        seen.add(body)
        initial = _INITIAL.fullmatch(body)
        change = _CHANGE.fullmatch(body)
        audit = _AUDIT.fullmatch(body)
        if initial:
            services.add(initial[1])
            fields = [("initial", initial[3], initial[4])]
        elif change:
            services.add(change[1])
            reasons.append(change[2])
            fields = [("current", change[3], change[4]), ("plan", change[5], change[6])]
        elif audit:
            reasons.append(audit[1])
            continue
        else:
            # An unparsed correction or truncated record may invalidate another value.
            return None
        for name, number, unit in fields:
            if number is not None:
                value = int(number) * _MS[unit]
                if values.setdefault(name, value) != value:
                    return None
    if len(services) != 1:
        return None
    return values, reasons


def answer_ticket(question: str, evidence: Sequence[str]) -> Optional[Union[int, str]]:
    """Evaluate supported operations using only the retrieved text and question."""
    q = re.sub(r"\s+", "", question).rstrip("？?")
    pair = re.fullmatch(
        rf"工单({_ID})(?:和|与)(?:工单)?({_ID})的?变更后生产超时相差多少秒(?:[？?]取绝对值。?)?", q
    )
    if pair:
        records = [_read(key, evidence) for key in pair.groups()]
        if any(r is None or "current" not in r[0] for r in records):
            return None
        delta = abs(records[0][0]["current"] - records[1][0]["current"])
    else:
        header = _HEADER.fullmatch(q)
        if not header or not q.startswith("工单"):
            return None
        record = _read(header[1], evidence)
        if record is None:
            return None
        values, reasons = record
        body = header[2].removeprefix("的")
        if re.fullmatch(r"(?:两条有关生产变更的记录给出的|生产变更)原因是否矛盾(?:[？?]必须见到两条记录才判断。?)?", body):
            if len(reasons) != 2 or "current" not in values:
                return None
            return "是" if reasons[0] != reasons[1] else "否"
        if "生产超时" not in body:
            return None
        expr = body.replace("变更后的生产超时", "变更后").removeprefix("生产超时")
        expr = expr.replace("尚未执行的计划值", "计划值")
        diff = re.fullmatch(_OPERAND + "减去" + _OPERAND + "是?多少秒", expr)
        more = re.fullmatch(_OPERAND + "比" + _OPERAND + r"多多少秒(?:[？?]可为负。?)?", expr)
        if not (diff or more):
            return None
        left, right = (_FIELDS[k] for k in (diff or more).groups())
        if left not in values or right not in values:
            return None
        delta = values[left] - values[right]
    return delta // 1000 if delta % 1000 == 0 else None
