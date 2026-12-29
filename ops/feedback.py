"""Evidence-driven review. No case IDs, reference traces, test labels or grader."""
from __future__ import annotations

from .answers import CONTRACT, parse_answer
from .runtime import encode
from .skills import facts, supports

MAX_REVIEWS = 2
MAX_REQUESTS = 7

# The same policy for every order. The model remains responsible for its final diagnosis.
GUIDE = """你是算力包订单复核员。前一次判断未通过证据检查。只使用下方实际观测重新判断。
按顺序核对业务规则，不要把包级库存差直接当成这笔订单的根因。
1. 已落库时，若缓存偏高且预热载入量高于当时数据库库存，选 WARMUP_DRIFT。库存正常时选 CONFIRMED。
2. 查无订单时，先检查投递和补偿信息。若不可用、互相冲突或 sampleAgeSec 超过 10 秒，证据不足，选 UNKNOWN。过期样本的 ageSec 无效。
3. 投递样本有效时，若已确认消费且本单待补偿，选 PERSIST_FAILED。
4. 仅当未确认、pending 大于零且没有待补偿时，才看 ageSec。超过 30 秒选 DELIVERY_DELAY，0 至 30 秒选 IN_FLIGHT。
不能确定就选 UNKNOWN。引用本次实际使用的工具，查无订单须引用投递和补偿工具，即使查询结果不可用。""" + CONTRACT

HINTS = {
    "format": "上次结果不符合输出协议。检查字段、诊断代码和引用数组。",
    "missing_read": "初次取证未覆盖必要记录。宿主已按订单状态补查，结合新增记录重新判断。",
    "citation": "引用缺失或引用了未读工具。用原始工具名列出依据，不得杜撰。",
    "unavailable": "关键记录不可用。不可用不等于没有补偿，也不能证明积压。",
    "stale": "采样已超出有效期。不能用消息等待时长替代采样新鲜度。",
    "ack": "核对消费是否已经确认、本单是否仍待补偿。已确认消费不能当作队列积压。",
    "clock": "分别核对样本年龄和消息等待时长，未消费本身无法证明超时。",
    "warmup": "核对缓存偏差方向和预热时的两个值。订单已落库无法证明库存一致。",
    "unsupported": "结论缺少必要事实支持。逐项核对实际观测和适用条件。"
}
SECOND_PASS = "再次复核。先排除失效观测，逐一验证上次结论的前提。不要沿用已被否决的假设。只输出最终 JSON。"


def required(obs):
    """Read only the branch justified by already observed facts."""
    need = ["order","stock"]
    f = facts(obs)
    if "missing" in f:
        need.extend(["delivery","compensation"])
    elif {"matched","higher"} <= f:
        need.append("warmup")
    return need


def complete(ticket):
    """Issue missing, bound, read-only probes once. An unavailable value is still a reading."""
    registry = ticket.registry()
    extra = []
    while True:
        name = next((k for k in required(ticket.observed) if k not in ticket.observed), None)
        if not name:
            return extra
        spec = registry.get(name)
        if not spec.read_only or not spec.idempotent or spec.is_async or name in extra:
            raise RuntimeError("Review only supports bound idempotent reads")
        spec.func()
        extra.append(name)


def problems(text, obs, *, archived=False):
    """Diagnose proof defects independently of the target label."""
    parsed = parse_answer(text)
    errors = []
    if parsed.error:
        errors.append("format")
    needs = set(required(obs))
    if not needs <= set(obs):
        errors.append("missing_read")
    if not needs <= set(parsed.evidence) <= set(obs):
        errors.append("citation")
    if parsed.error or "missing_read" in errors:
        return errors
    if not supports(parsed.cause, obs, parsed.evidence):
        q = obs.get("delivery", {})
        f = facts(obs)
        if "missing" in f and (q.get("unavailable") or obs["compensation"].get("unavailable")):
            errors.append("unavailable")
        elif "missing" in f and q.get("sampleAgeSec", -1) > 10:
            errors.append("stale")
        elif not archived and {"matched","higher"} <= f:
            # The order is already persisted. ACK is expected and cannot explain excess cache.
            errors.append("warmup")
        elif "ack" in f:
            errors.append("ack")
        elif "pending" in f:
            errors.append("clock")
        elif "higher" in f:
            errors.append("warmup")
        else:
            errors.append("unsupported")
    return errors


def observations(obs):
    """Include both raw facts and human-readable units. Never inject suggested labels."""
    lines = []
    if "warmup" in obs:
        w = obs["warmup"]
        lines.append(f"预热载入量 {w.get('loaded')}，预热时数据库库存 {w.get('dbAtLoad')}。")
    if "delivery" in obs:
        q = obs["delivery"]
        if q.get("unavailable"):
            lines.append("投递观测不可用。")
        else:
            lines.append(f"投递采样距观测时点 {q.get('sampleAgeSec')} 秒，消息等待 {q.get('ageSec')} 秒。")
            if q.get("acked") is not None:
                lines.append("消费位点已确认。" if q["acked"] else "消费位点尚未确认。")
    if "compensation" in obs:
        pending = obs["compensation"].get("pendingForOrder")
        lines.append({True:"该订单待落库补偿。",False:"该订单无待落库补偿。"}.get(pending,"补偿观测不可用。"))
    return "".join(lines)


def messages(text, before, after, round_no, *, archived=False):
    if not 1 <= round_no <= MAX_REVIEWS or not before.items() <= after.items():
        raise ValueError("Invalid evidence transition")
    errors = problems(text, before, archived=archived)
    if not errors or not set(required(after)) <= set(after):
        raise ValueError("Feedback requires a rejected proposal and complete probes")
    lines = ["前次提交的诊断代码：" + (parse_answer(text).cause or "格式无效")]
    lines.extend(HINTS[error] for error in errors)
    if round_no > 1:
        lines.append(SECOND_PASS)
    lines.extend([observations(after), "本单取证记录：" + encode(after),
                  "请在 evidence 中逐一引用这些工具：" + encode(required(after))])
    return [{"role":"system","content":GUIDE}, {"role":"user","content":"\n".join(lines)}]


async def reconcile(ticket, client, initial_status):
    """First response is already in client. Return a trace without modifying model answers."""
    history = []
    status = initial_status
    while True:
        text = client.final_text
        obs = dict(ticket.observed)
        issues = problems(text,obs)
        history.append(dict(text=text, tools=[e["tool"] for e in ticket.events],
                            status=status, errors=issues, requests=len(client.usage)))
        if (not issues or status != "COMPLETED" or len(history) > MAX_REVIEWS
                or len(client.usage) >= MAX_REQUESTS):
            return history
        complete(ticket)
        dialogue = messages(text, obs, ticket.observed, len(history))
        await client.reconsider(dialogue)
        status = "COMPLETED" if client.finish == "stop" else "INCOMPLETE"
