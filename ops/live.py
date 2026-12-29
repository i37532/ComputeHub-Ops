"""Paired, opt-in online experiment. One ticket = one fresh GLM-Harness session."""
from __future__ import annotations
import argparse
import asyncio
from contextlib import contextmanager
from datetime import datetime, timezone
import getpass
import hashlib
import http.client
import json
from pathlib import Path
import re
import time

from .agent import diagnose, INSTRUCTIONS
from .answers import CONTRACT, parse_answer
from .runtime import BASE, Ticket, LLMResponse, ToolCallItem, TOOLS, encode

ENDPOINTS = {
    "glm-4.7-flashx": ("open.bigmodel.cn", "/api/paas/v4/chat/completions"),
    "deepseek-flash": ("api.deepseek.com", "/chat/completions")
}
# Not supplied to the model. Case IDs and injection labels are omitted from prompts.
CASES = {
    "R01": ("重复投递", "CONFIRMED"), "R02": ("事务回滚", "PERSIST_FAILED"),
    "R03": ("消费积压", "DELIVERY_DELAY"), "R04": ("正常落库", "CONFIRMED"),
    "R05": ("遥测缺失", "UNKNOWN"), "R06": ("预热偏差", "WARMUP_DRIFT"),
    "R07": ("正常在途", "IN_FLIGHT"), "R08": ("遥测过期", "UNKNOWN")
}
PARAMS = dict(temperature=0, max_tokens=512, thinking={"type":"disabled"},
              stream=False, tool_choice="auto")
RULES = json.loads((BASE/"reports"/"skills.json").read_text(encoding="utf8"))


def protocol_id(ref, *, legacy=False):
    fields = [PARAMS, INSTRUCTIONS, RULES, TOOLS, ref]
    if not legacy:
        fields.append({"glm-4.7-flashx": CONTRACT, "parser": 2})
    return hashlib.sha256(encode(fields).encode()).hexdigest()

def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class BridgeTicket(Ticket):
    def __init__(self, code):
        if code not in CASES:
            raise ValueError("Invalid ticket")
        super().__init__({"id":code})
        self.errors = 0

    def fetch(self, name):
        if name not in TOOLS:
            raise ValueError("Unknown tool")
        con = http.client.HTTPConnection("127.0.0.1", 18975, timeout=8)
        try:
            con.request("GET","/probe/"+self.row["id"]+"/"+name)
            resp = con.getresponse()
            if resp.status != 200:
                raise RuntimeError("Lab unavailable")
            data = json.loads(resp.read(4096))
            if not isinstance(data,dict):
                raise ValueError("Missing evidence")
            return data
        except Exception:
            self.errors += 1
            raise
        finally:
            con.close()


def obtain_key(model, stored):
    host, path = ENDPOINTS[model]
    if stored:
        # Use the optional local helper only with the two official provider URLs.
        import importlib.util
        helper = BASE.parent/"AgentHarbor"/"runs"/"agentharbor_keys.py"
        if not helper.is_file():
            raise RuntimeError("Use interactive input without --stored")
        spec = importlib.util.spec_from_file_location("local_agentharbor_keys",helper)
        lib = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(lib)
        url = "https://"+host+path.removesuffix("/chat/completions")
        key = lib.key_for(url)
    else:
        key = getpass.getpass(f"{model} API key for {host}: ").strip()
    if not key or not key.isascii() or not key.isprintable():
        raise RuntimeError("Missing credential for "+host)
    return key


class OfficialClient:
    def __init__(self,model,key,folder):
        self.model=model
        self._key=key
        self.folder=folder
        self._connection = None
        self.response_contract = CONTRACT if model == "glm-4.7-flashx" else ""
        self.reset()

    def reset(self):
        """Clear per-ticket accounting. Only the HTTP transport can be reused."""
        self.usage=[]
        self.raw_cause=None
        self.final_format="none"
        self.final_text = ""
        self.finish = None

    @contextmanager
    def session(self):
        """Keep one provider connection for serial requests. Never retry a billed POST."""
        if self._connection is not None:
            raise RuntimeError("Session already active")
        self._connection = http.client.HTTPSConnection(ENDPOINTS[self.model][0], timeout=70)
        try:
            yield self
        finally:
            self._connection.close()
            self._connection = None

    def request(self, body):
        # Exact origin, no redirects, no ambient proxy or automatic retry.
        host, path = ENDPOINTS[self.model]
        connection=self._connection or http.client.HTTPSConnection(host,timeout=70)
        try:
            connection.request("POST",path,body=encode(body).encode("utf8"),
                               headers={"Content-Type":"application/json","Authorization":"Bearer "+self._key})
            reply=connection.getresponse()
            raw=reply.read(2_000_001)
            if reply.status!=200:
                raise RuntimeError("Provider HTTP "+str(reply.status))
            if len(raw)>2_000_000 or self._key.encode() in raw:
                raise RuntimeError("Rejected provider reply")
            return json.loads(raw)
        finally:
            if self._connection is None:
                connection.close()

    async def generate(self,messages,tools,step_idx=1):
        outgoing=[dict(m) for m in messages]
        outgoing[0]["content"]=outgoing[0]["content"].split("[QUOTA TASK]")[-1]
        if self.response_contract and self.response_contract not in outgoing[0]["content"]:
            raise ValueError("Missing response contract")
        if {t["function"]["name"] for t in tools} != set(TOOLS):
            raise ValueError("Unexpected tool set")
        payload=dict(model=self.model,messages=outgoing,tools=tools,**PARAMS)
        return await self._send(payload,step_idx)

    async def _send(self, payload, step_idx):
        if step_idx>7 or len(self.usage)>=7:
            raise RuntimeError("Step limit")
        budget=self.folder/"calls.txt"
        count=len(budget.read_text().splitlines()) if budget.exists() else 0
        if count>=112:
            raise RuntimeError("Request cap reached")
        with budget.open("a",encoding="utf8") as f:
            f.write(now()+" "+self.model+"\n")
        res=await asyncio.to_thread(self.request,payload)
        msg=res["choices"][0]["message"]
        u=res["usage"]
        name=str(res.get("model") or "")
        if not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,80}",name):
            raise ValueError("Unexpected model identifier")
        self.usage.append(dict(model=name,input=int(u["prompt_tokens"]),output=int(u["completion_tokens"])))
        calls=[]
        for i,c in enumerate(msg.get("tool_calls") or []):
            fn=c["function"]
            args=fn.get("arguments") or "{}"
            calls.append(ToolCallItem(c.get("id") or f"c{step_idx}_{i}",fn["name"],
                                      args if isinstance(args,str) else encode(args)))
        answer=msg.get("content") or ""
        if not calls:
            self.final_text = answer
            self.finish = res["choices"][0].get("finish_reason")
            parsed = parse_answer(answer)
            self.raw_cause = parsed.cause
            self.final_format = parsed.encoding if parsed.cause else "invalid"
        return LLMResponse(answer,calls,self.usage[-1]["input"],self.usage[-1]["output"],name)


def check(code, run, reference):
    expected=CASES[code][1]
    reads={e["tool"]:e["data"] for e in run["events"]}
    needed={"order","stock"}
    if expected=="WARMUP_DRIFT": needed.add("warmup")
    if expected in {"IN_FLIGHT","DELIVERY_DELAY","PERSIST_FAILED","UNKNOWN"}:
        needed.update(["delivery","compensation"])
    if not all(e["data"]==reference[code].get(e["tool"]) for e in run["events"]):
        return "state_changed"
    if run["status"]!="COMPLETED":
        return "not_completed"
    if not run["verified"]:
        return "invalid_or_unsupported"
    if run["cause"]!=expected:
        return "wrong_cause"
    if not needed <= set(run["evidence"]) <= set(reads):
        return "incomplete_evidence"
    return "ok"


def active():
    runs=BASE/"runs"
    session=json.loads((runs/"active.json").read_text())["session"]
    if not re.fullmatch("[0-9a-f]{32}",session):
        raise ValueError("Invalid lab id")
    folder=runs/session
    ref=json.loads((folder/"reference.json").read_text(encoding="utf8"))
    for code in CASES:
        t=BridgeTicket(code)
        if any(t.fetch(k)!=ref[code][k] for k in TOOLS):
            raise ValueError("Probe changed before model evaluation")
    return folder,ref


async def run_all(args):
    folder,ref=active()
    protocol=protocol_id(ref)
    print("All 40 live probes agree with the initial snapshot.",flush=True)
    if not args.run:
        return
    keys={m:obtain_key(m,args.stored) for m in ENDPOINTS}
    # One process at a time, one ongoing request per model at most.
    for i,code in enumerate(CASES):
        for m in (list(ENDPOINTS) if i%2==0 else list(reversed(ENDPOINTS))):
            path=folder/f"{m}-{code}.json"
            if path.exists():
                if json.loads(path.read_text())["protocol"]!=protocol:
                    raise ValueError("Experiment protocol changed")
                continue
            t=BridgeTicket(code)
            cli=OfficialClient(m,keys[m],folder)
            start=time.perf_counter()
            try:
                run=await diagnose(t,RULES,provider=cli)
            except Exception as e:
                status=str(e) if type(e) is RuntimeError and re.fullmatch(r"Provider HTTP \d{3}|Request cap reached",str(e)) else type(e).__name__
                print(m,code,"stopped:",status,flush=True)
                return 1
            elapsed=round(time.perf_counter()-start,3)
            reason=check(code,run,ref) if not t.errors else "tool_error"
            row=dict(protocol=protocol,model=m,ticket=code,expected=CASES[code][1],
                     returned=cli.raw_cause,format=cli.final_format,verdict=reason,
                     citations=run["evidence"],tools=[e["tool"] for e in t.events],
                     requests=len(cli.usage),usage=cli.usage,seconds=elapsed,utc=now())
            with path.open("x",encoding="utf8") as f:
                json.dump(row,f,ensure_ascii=True,indent=2)
            print(m,code,cli.raw_cause,reason,len(t.events),"reads",len(cli.usage),"responses",elapsed,"s",flush=True)


if __name__=="__main__":
    ap=argparse.ArgumentParser(description="Verify the local lab. --run calls both providers and may incur fees.")
    ap.add_argument("--run",action="store_true")
    ap.add_argument("--stored",action="store_true",help="Use the existing AgentHarbor helper on this Windows PC")
    raise SystemExit(asyncio.run(run_all(ap.parse_args())))
