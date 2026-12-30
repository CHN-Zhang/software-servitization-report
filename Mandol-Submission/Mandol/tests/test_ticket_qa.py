import pytest

from mandol.llm.ticket_qa import answer_ticket


START = "工单 OPS-71 支付服务初始记录，生产超时为2分钟，测试超时为13秒。"
END = "工单 OPS-71 支付服务变更，因带宽不足将生产超时改为90000毫秒。计划改为45秒，尚未执行。"
AUDIT = "工单 OPS-71 回访记录确认生产变更原因是带宽不足。"
DELTA = "工单 OPS-71 的生产超时变更后减去初始值是多少秒？"
CONFLICT = "工单 OPS-71 生产变更原因是否矛盾？"


def test_signed_arithmetic():
    evidence = [END, START, START.replace("71", "710").replace("2分钟", "5分钟")]
    assert answer_ticket(DELTA, evidence) == -30
    assert answer_ticket("工单OPS-71生产超时初始值减去变更后是多少秒？", evidence) == 30
    assert answer_ticket("工单OPS-71计划值比变更后的生产超时多多少秒？", evidence) == -45
    assert answer_ticket(DELTA, [START, END.replace("90000", "120000")]) == 0
    other = END.replace("71", "72").replace("90000", "130000")
    assert answer_ticket("工单OPS-71与工单OPS-72变更后生产超时相差多少秒？", [END, other]) == 40


def test_two_independent_cause_records():
    assert answer_ticket(CONFLICT, [END, AUDIT]) == "否"
    assert answer_ticket(CONFLICT, [END, END.replace("带宽不足", "证书过期")]) == "是"
    assert answer_ticket(CONFLICT, [END, "批次 B6 " + END]) is None
    assert answer_ticket(CONFLICT, [END, AUDIT, END.replace("带宽不足", "证书过期")]) is None


@pytest.mark.parametrize("records", [
    [END], [START], [START, END, END.replace("90000", "30000")],
    [START, END.replace("支付", "退款")], [START, END.replace("90000", "90100")],
    [START, END.replace("将生产", "未将生产")],
    [START, END, "工单 OPS-71 上述变更已撤回。"],
    [START, END.replace("OPS-71", "OPS-710")],
])
def test_ambiguous_or_incomplete(records):
    assert answer_ticket(DELTA, records) is None


@pytest.mark.parametrize("question", [
    DELTA.replace("生产", "预发"), DELTA.replace("秒", "毫秒"),
    DELTA.replace("减去", "加上"), "工单OPS-71的审批人是谁？",
])
def test_unsupported_intent(question):
    assert answer_ticket(question, [START, END]) is None
