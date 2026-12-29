"""One fresh GLM conversation per live ticket, scored by two parser versions."""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import time

from .answers import parse_answer
from .audit import load, require, validate_reference
from .live import (BASE, CASES, RULES, BridgeTicket, OfficialClient, active, check, diagnose,
                   now, obtain_key, protocol_id)
from .runtime import TITLES, TOOLS
from .skills import supports

MODEL = "glm-4.7-flashx"
REPORT = BASE / "reports" / "glm-recheck"


def safe_answer(text):
    """Allow only the diagnostic enum, tool names and JSON syntax into public artifacts."""
    tokens = set(re.findall(r"[A-Za-z_]+", text))
    if (len(text) <= 1024 and re.fullmatch(r'[\s\x60{}\[\]:,"A-Za-z_]+', text)
            and tokens <= set(TITLES) | set(TOOLS) | {"cause","evidence","json","JSON"}):
        return text
    return None


def score(text, code, names, status, ref, *, legacy):
    parsed = parse_answer(text, legacy=legacy)
    obs = {k:ref[code][k] for k in names}
    proof = list(parsed.evidence)
    verified = parsed.error is None and supports(parsed.cause, obs, proof)
    run = dict(cause=parsed.cause, status=status, verified=verified, evidence=proof,
               events=[dict(tool=k,data=v) for k,v in obs.items()])
    return dict(encoding=parsed.encoding, cause=parsed.cause, error=parsed.error,
                citations=proof, verdict=check(code,run,ref))


class GLMReview(OfficialClient):
    def request(self, body):
        if len((self.folder / "calls.txt").read_text().splitlines()) > 56:
            raise RuntimeError("Request cap reached")
        return super().request(body)


async def collect(stored):
    root, ref = active()
    validate_reference(ref)
    folder = root / "glm-recheck"
    folder.mkdir(exist_ok=True)
    digest = protocol_id(ref)
    print("Checked 40 live observations. Same as baseline:",
          ref == load(BASE / "reports/live/observations.json"), flush=True)
    with GLMReview(MODEL, obtain_key(MODEL,stored), folder).session() as client:
        for code in CASES:
            path = folder / f"{code}.json"
            if path.exists():
                require(load(path)["protocol"] == digest, "Protocol changed")
                continue
            if (folder / "calls.txt").exists():
                require(len((folder / "calls.txt").read_text().splitlines()) <= 49, "Insufficient request budget")
            client.reset()
            t = BridgeTicket(code)
            start = time.perf_counter()
            try:
                run = await diagnose(t, RULES, provider=client)
            except Exception as e:
                detail = str(e) if type(e) is RuntimeError and re.fullmatch(r"Provider HTTP \d{3}|Request cap reached", str(e)) else type(e).__name__
                print(code,"stopped:",detail,flush=True)
                return 1
            elapsed = round(time.perf_counter()-start, 3)
            tools = [e["tool"] for e in t.events]
            result = dict(protocol=digest, model=MODEL, ticket=code, expected=CASES[code][1],
                          tools=tools, usage=client.usage, seconds=elapsed, utc=now(),
                          status=run["status"], finish=client.finish,
                          answer=safe_answer(client.final_text))
            for key in ("old_parser", "new_parser"):
                result[key] = score(client.final_text, code, tools, run["status"], ref,
                                    legacy=key == "old_parser")
            actual = check(code, run, ref) if not t.errors else "tool_error"
            require(result["new_parser"]["verdict"] == actual, "Harness and independent verification disagree")
            with path.open("x",encoding="utf8") as fp:
                json.dump(result,fp,ensure_ascii=True,indent=2)
            print(code, result["new_parser"]["encoding"],client.raw_cause,
                  result["old_parser"]["verdict"],"->",actual,
                  len(tools),"reads",len(client.usage),"requests",elapsed,"s",flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run",action="store_true",required=True,help="Billable GLM calls")
    parser.add_argument("--stored",action="store_true",help="Use the optional local credential helper")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(collect(args.stored)))
