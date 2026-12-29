"""Reconstruct a historical turn in GLM-Harness with the network seam stubbed out."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from .agent import AgentHarness, diagnose
from .audit import load, require
from .four_rounds import explain
from .fourth import FOURTH, PairedClient
from .freshness import present
from .recover import MODEL, THIRD, RULES, RecoveryClient
from .runtime import Ticket, encode


def inspect_tools(messages,events):
    """Join assistant calls to observations by ID. Validate the actual outgoing contents."""
    calls = [(fn["id"],fn["function"]["name"]) for msg in messages if msg["role"]=="assistant"
             for fn in msg.get("tool_calls",[])]
    tools = [msg for msg in messages if msg["role"]=="tool"]
    require(calls==[(msg["tool_call_id"],msg["name"]) for msg in tools],"Broken tool association")
    require(len(events)==len(tools),"Missing or extra observations")
    for event,msg in zip(events,tools):
        require(event["tool"]==msg["name"] and encode(event["data"])==msg["content"],
                "Tool payload differs from bound record")
    return [m["name"] for m in tools]


async def replay(code, previous):
    directory = THIRD if previous else FOURTH
    saved = next(r for r in load(directory/"trials.json") if r["model"]==MODEL and r["ticket"]==code)
    first = saved["attempts"][0]
    ref = load(directory/"observations.json")[code]
    ticket = Ticket(ref if previous else present(ref))
    observed = {}
    def transport(body):
        delivered = inspect_tools(body["messages"],ticket.events)
        if not delivered:
            msg = {"tool_calls":[dict(id=f"probe-{i}",function=dict(name=k,arguments="{}"))
                                 for i,k in enumerate(first["tools"])]}
        else:
            observed["tools"] = delivered
            msg = {"content":first["answer"]}
        return {"model":MODEL,"choices":[dict(message=msg,finish_reason="stop")],
                "usage":dict(prompt_tokens=1,completion_tokens=1)}
    run = AgentHarness.run
    async def capture(harness,*args,**kwargs):
        result = await run(harness,*args,**kwargs)
        observed["unaltered"] = result.final_answer==first["answer"]
        return result
    with TemporaryDirectory() as d,patch.object(AgentHarness,"run",capture):
        client = (RecoveryClient if previous else PairedClient)(MODEL,"",Path(d))
        with patch.object(client,"request",side_effect=transport):
            result = await diagnose(ticket,RULES,provider=client)
    require(observed["tools"]==first["tools"] and observed["unaltered"],"Harness replay mismatch")
    trace = explain(code)["traces"][0 if previous else 1]["steps"]
    return dict(ticket=code,round=3 if previous else 4,status=result["status"],**observed,
                verified_review_hashes=len(trace)-1,final=trace[-1]["answer"],issues=trace[-1]["problems"])


async def run_probes():
    return [await replay(c,prev) for c in ("R03","R06") for prev in (True,False)]


if __name__=="__main__":
    print(json.dumps(asyncio.run(run_probes()),indent=2))
