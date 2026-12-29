"""The model sees only usable telemetry. The original readings stay with the verifier."""
from __future__ import annotations

from . import feedback
from .answers import CONTRACT

TTL_SECONDS = 10
# Identical for both providers. No per-case labels, IDs or expected answers.
OUTPUT = CONTRACT + (
    "\n先查验单据证据是否可用。unavailable=true 表示没有可用证据，"
    "过期记录不能说明消息是否确认、是否积压或等待了多久。不得由共享库存反推单笔投递情况。"
)


def visible(name, reading):
    if name != "delivery":
        return dict(reading)
    # Missing, untrusted and expired measurements all fail closed. Only good readings
    # can supply a queue length, a waiting time or an acknowledgement to the model.
    if reading.get("unavailable") is True:
        return {"unavailable":True}
    age = reading.get("sampleAgeSec")
    if type(age) is not int or age < 0:
        return {"unavailable":True,"reason":"invalid_timestamp"}
    if age > TTL_SECONDS:
        return {"unavailable":True,"reason":"expired"}
    return dict(reading)


def present(obs):
    return {name:visible(name,value) for name,value in obs.items()}


def review_messages(original):
    """Retain the problem description and citations, not the rejected decision."""
    system, user = original
    if system["content"] != feedback.GUIDE or not user["content"].startswith("前次提交的诊断代码"):
        raise ValueError("Unexpected feedback format")
    body = user["content"].split("\n",1)[1]
    return [dict(system), {"role":"user", "content":"独立复核有效证据。不可用的观测不能支持确定性归因。\n"+body}]
