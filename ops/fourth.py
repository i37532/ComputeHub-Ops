"""Fourth round: a paired live run. Score the unchanged model reply on raw observations."""
from __future__ import annotations
import argparse
import asyncio
from contextlib import ExitStack
import json
from pathlib import Path
import re
import time

from . import feedback, freshness
from .audit import load, require, validate_reference
from .live import (BASE, CASES, ENDPOINTS, RULES, OfficialClient, BridgeTicket, active,
                   diagnose, now, obtain_key)
from .recover import THIRD, REVIEW_PARAMS, digest, graded_attempts, version

FOURTH = BASE/"reports"/"paired-freshness"


def protocol(ref):
    return digest([version(ref),list(ENDPOINTS),freshness.OUTPUT,
                   Path(freshness.__file__).read_text(encoding="utf8")])


class WindowTicket(BridgeTicket):
    def __init__(self,code):
        super().__init__(code)
        self.original = []

    def fetch(self,name):
        raw = super().fetch(name)
        self.original.append((name,raw))
        return freshness.visible(name,raw)


class PairedClient(OfficialClient):
    def __init__(self,model,key,folder):
        super().__init__(model,key,folder)
        self.response_contract = freshness.OUTPUT
        self.last_reply = None

    def request(self,body):
        # A slow turn for the other provider may outlive this origin's keep-alive.
        # Close an idle socket before sending a new POST. Never auto-replay a POST.
        if (self._connection is not None and self.last_reply is not None
                and time.monotonic()-self.last_reply > 20):
            self._connection.close()
        answer = super().request(body)
        self.last_reply = time.monotonic()
        return answer

    def reset(self):
        super().reset()
        self.reviews = []

    async def reconsider(self, messages):
        if len(self.reviews) >= feedback.MAX_REVIEWS:
            raise RuntimeError("Review limit")
        final = freshness.review_messages(messages)
        self.reviews.append(digest(final))
        self.final_text,self.finish = "",None
        await self._send(dict(model=self.model,messages=final,**REVIEW_PARAMS),len(self.usage)+1)


def record(ticket,client,history,ref,seconds):
    code = ticket.row["id"]
    require(not ticket.errors and len(ticket.events)==len(ticket.original), "Incomplete probes")
    for event,(k,raw) in zip(ticket.events,ticket.original):
        require(raw==ref[code][k] and event["tool"]==k and event["data"]==freshness.visible(k,raw),
                "Unexpected probe change")
    # No grade, case label or raw expired field is sent back to the agent.
    return dict(protocol=protocol(ref),model=client.model,ticket=code,expected=CASES[code][1],
                attempts=graded_attempts(code,client,history,ref),usage=client.usage,seconds=seconds,utc=now())


async def collect(stored):
    root,ref = active()
    validate_reference(ref)
    folder = root/"paired-freshness"
    folder.mkdir(exist_ok=True)
    print("40 probes checked. Same values as round 3:",ref==load(THIRD/"observations.json"),flush=True)
    with ExitStack() as stack:
        clients = {m:stack.enter_context(PairedClient(m,obtain_key(m,stored),folder).session())
                   for m in ENDPOINTS}
        for i,code in enumerate(CASES):
            for model in (list(clients) if i%2==0 else list(reversed(clients))):
                path = folder/f"{model}-{code}.json"
                if path.exists():
                    require(load(path)["protocol"]==protocol(ref),"Protocol changed")
                    continue
                client = clients[model]
                client.reset()
                ticket = WindowTicket(code)
                started = time.perf_counter()
                try:
                    result = await diagnose(ticket,RULES,provider=client)
                    history = await feedback.reconcile(ticket,client,result["status"])
                except Exception as e:
                    detail = str(e) if type(e) is RuntimeError and re.fullmatch(r"Provider HTTP \d{3}|Request cap reached",str(e)) else type(e).__name__
                    print(model,code,"stopped:",detail,flush=True)
                    return 1
                row = record(ticket,client,history,ref,round(time.perf_counter()-started,3))
                with path.open("x",encoding="utf8") as fp:
                    json.dump(row,fp,ensure_ascii=True,indent=2)
                print(model,code,[(a["grade"]["cause"],a["grade"]["verdict"]) for a in row["attempts"]],
                      len(ticket.events),"reads",len(client.usage),"requests",flush=True)


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run",action="store_true",required=True,help="Billable calls to GLM and DeepSeek")
    parser.add_argument("--stored",action="store_true",help="Use the optional local credential helper")
    args=parser.parse_args()
    raise SystemExit(asyncio.run(collect(args.stored)))
