"""Frozen, label-blind recovery policy. Only a ticket's actual readings enter the review."""
from __future__ import annotations

from . import feedback
from .answers import CONTRACT, parse_answer
from .fourth import PairedClient
from .harness_probe import inspect_tools
from .recover import REVIEW_PARAMS, digest
from .runtime import encode
from .skills import facts

GUIDE = """核查单笔配额订单与库存是否一致。按业务分支逐项核实，只能输出一个诊断代码。
A. 订单存在：优先比较库存。若缓存高于数据库且预热载入值也比当时数据库高，应报告 WARMUP_DRIFT。只有库存正常才报告 CONFIRMED。订单存在本身不能排除异常。
B. 查无订单：先查投递采样和本单补偿。必要观测不可用、过期或冲突，报告 UNKNOWN。
B1. 样本有效、已消费且有待落库补偿，报告 PERSIST_FAILED。
B2. 样本有效、未消费、排队数大于零且无补偿：等待超过 30 秒报告 DELIVERY_DELAY，未超过 30 秒报告 IN_FLIGHT。
不要把采样年龄当成等待时长。若判断已有充分证据，禁止无理由弃答。""" + CONTRACT


def sufficient(obs):
    """Only reject an abstention when mutually consistent evidence is present."""
    f = facts(obs)
    if "matched" in f:
        if {"higher","load_gap"} <= f:
            w = obs["warmup"]
            return w["loaded"] > w["dbAtLoad"]
        return obs["stock"].get("consistent") is True and not f.intersection({"higher","lower","load_gap"})
    if not {"missing","lower"} <= f:
        return False
    if {"ack","compensating"} <= f:
        return True
    return {"pending","clean"} <= f and bool({"old","recent"} & f)


def issues(text,obs):
    failures = feedback.problems(text,obs)
    if not failures and parse_answer(text).cause=="UNKNOWN" and sufficient(obs):
        return ["unsupported_abstention"]
    return failures


def focus(obs):
    """Convert measurements into unit-aware comparisons, never a class or a score."""
    required = feedback.required(obs)
    package = obs["stock"]
    redis,db = package.get("redisStock"),package.get("dbAvailableStock")
    lines = ["订单查询 HTTP "+str(obs["order"].get("http"))]
    if type(redis) is int and type(db) is int:
        lines.append(f"当前缓存减数据库 = {redis} - {db} = {redis-db:+d}")
    if "warmup" in required:
        w = obs["warmup"]
        if "loaded" in w and "dbAtLoad" in w:
            loaded,initial = w["loaded"],w["dbAtLoad"]
            lines.append(f"预热载入减当时数据库 = {loaded} - {initial} = {loaded-initial:+d}")
        else:
            lines.append("预热数据不可用")
    if "delivery" in required:
        q,c = obs["delivery"],obs["compensation"]
        if q.get("unavailable"):
            lines.append("投递记录不可用，无法推断位点或等待时长")
        else:
            lines.append(f"投递样本有效，采样年龄 {q['sampleAgeSec']} 秒")
            lines.append(f"已确认消费={q['acked']}，待消费数={q['pending']}")
            age = q["ageSec"]
            lines.append(f"等待时长减等待阈值 = {age} - 30 = {age-30:+d} 秒")
        lines.append("本单存在待落库补偿="+str(c.get("pendingForOrder","不可用")))
    return lines


def review_prompt(text,before,after,index):
    why = issues(text,before)
    need = feedback.required(after)
    if not why or not before.items()<=after.items() or not set(need)<=set(after):
        raise ValueError("Invalid proposal transition")
    if not 1<=index<=feedback.MAX_REVIEWS:
        raise ValueError("Review cap")
    lines = ["复核这笔工单，遵循系统规则。"]
    if "unsupported_abstention" in why:
        lines.append("你认为证据不足。必要记录现已齐全且未发现冲突，请根据实际数值重新判断。")
    if "missing_read" in why:
        lines.append("缺失的必要查询已补齐，原先未查询不表示记录不可用。")
    if "format" in why or "citation" in why:
        lines.append("仅输出 JSON，字段名严格使用 cause 和 evidence。")
    if "warmup" in need:
        lines.append("必须先核实两个库存差值，判断是否存在持续偏差，再考虑是否可以报告正常。")
    if "delivery" in need:
        lines.append("先核对投递有效性、位点和补偿，再按等待阈值核对。")
    if index==1:
        lines.append("必要观测："+encode({k:after[k] for k in need}))
    else:
        lines.append("上次复核仍有冲突。本次仅使用下列比较结果，注意正负号，排除不满足前提的说法。")
    lines += focus(after)
    lines.append("evidence 数组应完整引用这些已读工具："+encode(need))
    return [{"role":"system","content":GUIDE},{"role":"user","content":"\n".join(lines)}]


class VerifiedClient(PairedClient):
    """Keep the round-four initial request. Check the harness/provider boundary in real time."""
    def reset(self):
        super().reset()
        self.forwarded = []
        self.ticket = None

    def request(self,body):
        if "tools" in body:
            names = inspect_tools(body["messages"],self.ticket.events)
            self.forwarded.append(dict(tools=names,values=digest([e["data"] for e in self.ticket.events])))
        return super().request(body)

    async def reconsider(self,messages):
        if len(self.reviews)>=feedback.MAX_REVIEWS or messages[0]["content"]!=GUIDE:
            raise RuntimeError("Invalid review request")
        self.reviews.append(digest(messages))
        self.final_text, self.finish = "",None
        await self._send(dict(model=self.model,messages=messages,**REVIEW_PARAMS),len(self.usage)+1)


async def reconcile(ticket, client, initial_status):
    history = []
    status = initial_status
    while True:
        text = client.final_text
        obs = dict(ticket.observed)
        errors = issues(text,obs)
        history.append(dict(text=text,tools=[e["tool"] for e in ticket.events],
                            status=status,errors=errors,requests=len(client.usage)))
        if (not errors or status!="COMPLETED" or len(history)>feedback.MAX_REVIEWS
                or len(client.usage)>=feedback.MAX_REQUESTS):
            return history
        feedback.complete(ticket)
        await client.reconsider(review_prompt(text,obs,ticket.observed,len(history)))
        status = "COMPLETED" if client.finish=="stop" else "INCOMPLETE"
