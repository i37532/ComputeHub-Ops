"""Run a single provider on both splits. The worker never opens held-out labels."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import random
import re
import time

from .audit import load, require
from .fifth_policy import VerifiedClient, reconcile
from .fourth import WindowTicket, FOURTH
from .live import BASE, CASES, RULES, ENDPOINTS, diagnose, now, obtain_key
from .recheck import safe_answer
from .recover import digest
from .runtime import Ticket, TOOLS
from .freshness import visible

FIFTH = BASE/"reports"/"fifth"
HOLDOUT = tuple(f"H{i:02}" for i in range(1,13))
CODES = [*CASES,*HOLDOUT]
ORDER = random.Random(20261229).sample(CODES,len(CODES))
LOCKED = ("fifth_policy","harness_probe","agent","runtime","skills","live","feedback","answers",
          "freshness","fourth","recover","recheck")


def files():
    paths = [f"ops/{name}.py" for name in LOCKED]+["reports/skills.json"]
    return {p:hashlib.sha256((BASE/p).read_text(encoding="utf8").encode()).hexdigest() for p in paths}


def check_locks():
    lock = load(BASE/"data"/"round5-lock.json")
    require(files()==lock["policy"],"Frozen policy changed")
    for name,sha in lock["fixtures"].items():
        if name.startswith("lab/"):
            require(hashlib.sha256((BASE/name).read_text(encoding="utf8").encode()).hexdigest()==sha,
                    "Fixture definitions changed")
    return digest(lock)


class LabTicket(WindowTicket):
    def __init__(self,code):
        require(code in CODES,"Unknown ticket")
        Ticket.__init__(self,{"id":code})
        self.errors = 0
        self.original = []


def preflight():
    session = load(BASE/"runs"/"active.json")["session"]
    require(re.fullmatch("[a-f0-9]{32}",session),"Bad session")
    path = BASE/"runs"/session
    ref = load(path/"reference.json")
    require(set(ref)==set(CODES),"Start scripts/live-stack.ps1 -Fifth")
    check_locks()
    for code in CODES:
        t = LabTicket(code)
        for k in TOOLS:
            t.fetch(k)
        require(dict(t.original)==ref[code],"Probe drift")
    old = load(FOURTH/"observations.json")
    require(len({digest(ref[c]) for c in HOLDOUT})==len(HOLDOUT),"Duplicate held-out input")
    require(not {digest(r) for r in old.values()} & {digest(ref[c]) for c in HOLDOUT},"Repeated input")
    print("100 probes checked; no exact input overlap; raw regression differences:",
          [k for k in CASES if old[k]!=ref[k]],flush=True)
    return path,ref


def protocol(ref):
    return digest([check_locks(),ref,ORDER])


def snapshot(t,provider,history,ref,seconds,key):
    require(not t.errors and len(t.events)==len(t.original),"Incomplete probe trace")
    for e,(name,raw) in zip(t.events,t.original):
        require(e["tool"]==name and ref[t.row["id"]][name]==raw and e["data"]==visible(name,raw),
                "Changed input")
    steps = []
    for i,h in enumerate(history):
        steps.append(dict(answer=safe_answer(h["text"]),tools=h["tools"],status=h["status"],
                          requests=h["requests"],errors=h["errors"],
                          feedback_sha256=provider.reviews[i-1] if i else None))
    return dict(protocol=key,model=provider.model,ticket=t.row["id"],attempts=steps,
                forwarded=provider.forwarded,usage=provider.usage,seconds=seconds,utc=now())


async def run(args):
    path,ref = preflight()
    if not args.run:
        return
    model = args.run
    folder = path/"round5"/model
    folder.mkdir(parents=True,exist_ok=True)
    key = protocol(ref)
    with VerifiedClient(model,obtain_key(model,args.stored),folder).session() as client:
        for code in ORDER:
            out = folder/f"{code}.json"
            if out.exists():
                require(load(out)["protocol"]==key,"Incompatible resume")
                continue
            ticket = LabTicket(code)
            client.reset()
            client.ticket = ticket
            started = time.perf_counter()
            try:
                initial = await diagnose(ticket,RULES,provider=client)
                history = await reconcile(ticket,client,initial["status"])
            except Exception as error:
                detail = str(error) if type(error) is RuntimeError and re.fullmatch(
                    r"Provider HTTP \d{3}|Request cap reached",str(error)) else type(error).__name__
                print(model,code,"stopped",detail,flush=True)
                return 1
            row = snapshot(ticket,client,history,ref,round(time.perf_counter()-started,3),key)
            with out.open("x",encoding="utf8") as fp:
                json.dump(row,fp,indent=2,ensure_ascii=True)
            print(model,code,len(client.usage),"responses",len(history)-1,"reviews",flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run",choices=ENDPOINTS,help="Paid live calls for this model only")
    parser.add_argument("--stored",action="store_true",help="Optional local credential helper")
    raise SystemExit(asyncio.run(run(parser.parse_args())))
