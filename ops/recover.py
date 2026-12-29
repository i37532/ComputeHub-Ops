"""Round 3. GLM first proposals use the round 2 provider and harness unchanged."""
from __future__ import annotations
import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import re
import time

from . import feedback
from .audit import load, require, validate_reference
from .live import (BASE, CASES, PARAMS, RULES, BridgeTicket, active, diagnose,
                   now, obtain_key, protocol_id)
from .recheck import GLMReview, MODEL, REPORT, safe_answer, score
from .runtime import encode

THIRD = BASE/"reports"/"glm-recovery"
REVIEW_PARAMS = {k:v for k,v in PARAMS.items() if k != "tool_choice"}


def version(ref):
    policy = Path(feedback.__file__).read_text(encoding="utf8")
    return hashlib.sha256(encode([protocol_id(ref),policy,REVIEW_PARAMS]).encode()).hexdigest()


def digest(messages):
    return hashlib.sha256(encode(messages).encode()).hexdigest()


class RecoveryClient(GLMReview):
    def reset(self):
        super().reset()
        self.reviews = []

    async def reconsider(self, messages):
        if len(self.reviews) >= feedback.MAX_REVIEWS or messages[0]["content"] != feedback.GUIDE:
            raise RuntimeError("Invalid review")
        self.reviews.append(digest(messages))
        self.final_text, self.finish = "", None
        # No write tools, arbitrary calls, implicit provider retries or answer correction.
        await self._send(dict(model=self.model, messages=messages, **REVIEW_PARAMS), len(self.usage)+1)


def record(code, client, ticket, history, ref, seconds):
    """Only after the agent has stopped do we access labels, references or scores."""
    require(not ticket.errors and all(event["data"]==ref[code][event["tool"]] for event in ticket.events),
            "Observation changed")
    return dict(protocol=version(ref),model=MODEL,ticket=code,expected=CASES[code][1],
                attempts=graded_attempts(code,client,history,ref),usage=client.usage,seconds=seconds,utc=now())


def graded_attempts(code,client,history,ref):
    trials = []
    for i,step in enumerate(history):
        text = step["text"]
        marked = score(text,code,step["tools"],step["status"],ref,legacy=False)
        trials.append(dict(answer=safe_answer(text), tools=step["tools"], status=step["status"],
                           requests=step["requests"], errors=step["errors"], grade=marked,
                           feedback_sha256=client.reviews[i-1] if i else None))
    return trials


async def collect(stored):
    root, ref = active()
    validate_reference(ref)
    folder = root/"glm-recovery"
    folder.mkdir(exist_ok=True)
    print("Checked 40 live observations. Same as round 2:",
          ref == load(REPORT/"observations.json"), flush=True)
    with RecoveryClient(MODEL,obtain_key(MODEL,stored),folder).session() as client:
        for code in CASES:
            path = folder/f"{code}.json"
            if path.exists():
                require(load(path)["protocol"] == version(ref), "Protocol changed")
                continue
            calls = folder/"calls.txt"
            if calls.exists():
                require(len(calls.read_text().splitlines()) <= 56 - feedback.MAX_REQUESTS, "Insufficient budget")
            client.reset()
            t = BridgeTicket(code)
            start = time.perf_counter()
            try:
                run = await diagnose(t,RULES,provider=client)
                history = await feedback.reconcile(t,client,run["status"])
            except Exception as e:
                detail = str(e) if type(e) is RuntimeError and re.fullmatch(r"Provider HTTP \d{3}|Request cap reached",str(e)) else type(e).__name__
                print(code,"stopped:",detail,flush=True)
                return 1
            row = record(code,client,t,history,ref,round(time.perf_counter()-start,3))
            with path.open("x",encoding="utf8") as out:
                json.dump(row,out,indent=2,ensure_ascii=True)
            print(code,[(a["grade"]["cause"],a["errors"],a["grade"]["verdict"]) for a in row["attempts"]],
                  len(t.events),"reads",len(client.usage),"requests",flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run",action="store_true",required=True,help="Billable GLM run")
    parser.add_argument("--stored",action="store_true",help="Use the optional local helper")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(collect(args.stored)))
