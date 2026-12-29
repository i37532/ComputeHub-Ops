"""Verify a paired lab batch without any network access. Export only allowlisted fields."""
from __future__ import annotations

import argparse
import csv
from datetime import datetime
import json
import math
from pathlib import Path
from statistics import median

from .live import CASES, ENDPOINTS, check, protocol_id
from .runtime import BASE, TOOLS, TITLES
from .skills import supports

SCHEMA = {
    "order": {"status": str, "http": int},
    "stock": {"dbAvailableStock": int, "redisStock": int, "orderCount": int,
              "distinctTenants": int, "consistent": bool},
    "warmup": {"loaded": int, "dbAtLoad": int},
    "delivery": {"acked": bool, "pending": int, "ageSec": int, "sampleAgeSec": int},
    "compensation": {"pendingForOrder": bool},
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def load(path):
    return json.loads(path.read_text(encoding="utf8"))


def validate_reference(ref):
    require(set(ref) == set(CASES), "Missing or unexpected tickets")
    for code, obs in ref.items():
        require(set(obs) == set(TOOLS), "Unexpected tool set")
        for name, data in obs.items():
            if code == "R05" and name in ("delivery", "compensation"):
                require(set(data) == {"unavailable"} and data["unavailable"] is True, "Missing telemetry")
                continue
            types = SCHEMA[name]
            require(set(data) == set(types) and all(type(data[k]) is t for k,t in types.items()),
                    "Unexpected observation fields")
        require((obs["order"]["http"], obs["order"]["status"]) in
                {(404, "NOT_FOUND"), (200, "CONFIRMED")}, "Unexpected order values")
        require(supports(CASES[code][1], obs, list(TOOLS)), "Inconsistent reference")
    require(ref["R08"]["delivery"]["sampleAgeSec"] > 10, "Stale sample expected")


def validate(rows, ref, attempts):
    """Check saved observations, recorded verdicts and token accounting, never model text."""
    validate_reference(ref)
    protocol = rows[0]["protocol"] if rows else None
    require(protocol in (protocol_id(ref),protocol_id(ref, legacy=True)), "Unrecognized protocol")
    remaining = {(model,code) for code in CASES for model in ENDPOINTS}
    for r in rows:
        require(set(r) == {"protocol","model","ticket","expected","returned","format","verdict",
                           "citations","tools","requests","usage","seconds","utc"}, "Unknown field")
        code, model = r["ticket"], r["model"]
        require((model,code) in remaining, "Duplicate or unexpected row")
        remaining.remove((model,code))
        require(r["protocol"] == protocol and r["expected"] == CASES[code][1], "Changed protocol or label")
        require(r["returned"] in TITLES or r["returned"] is None, "Unrecognized result")
        require(r["format"] in {"json","fenced_json","invalid","none"} and
                (r["format"] in {"json","fenced_json"}) == (r["returned"] is not None), "Format mismatch")
        require(r["verdict"] in {"ok","state_changed","not_completed","invalid_or_unsupported",
                                  "wrong_cause","incomplete_evidence","tool_error"}, "Bad verdict")
        require(set(r["citations"]) <= set(r["tools"]) <= set(TOOLS), "Unobserved citation")
        require(1 <= len(r["usage"]) == r["requests"] <= 7, "Request count mismatch")
        for u in r["usage"]:
            require(set(u) == {"model","input","output"} and u["model"] == model and
                    all(type(u[k]) is int and u[k] >= 0 for k in ("input","output")), "Bad usage")
        require(datetime.fromisoformat(r["utc"]).isoformat(timespec="seconds") == r["utc"]
                and math.isfinite(r["seconds"]) and r["seconds"] >= 0, "Bad timing")
        # Invalid final answers are intentionally discarded, so only retained proofs are replayable.
        if r["verdict"] in {"ok","wrong_cause","incomplete_evidence"}:
            obs = {name:ref[code][name] for name in r["tools"]}
            run = {"status":"COMPLETED", "cause":r["returned"], "evidence":r["citations"],
                   "verified":supports(r["returned"],obs,r["citations"]),
                   "events":[{"tool":k,"data":v} for k,v in obs.items()]}
            require(check(code,run,ref) == r["verdict"], "Verdict unsupported by evidence")
    require(not remaining, "Incomplete batch")
    require(set(attempts) == set(ENDPOINTS) and all(type(n) is int and n >= 0 for n in attempts.values())
            and sum(attempts.values()) <= 112, "Invalid request budget")
    out = {}
    for model in ENDPOINTS:
        group = [r for r in rows if r["model"] == model]
        usage = [u for r in group for u in r["usage"]]
        require(attempts[model] >= len(usage), "More replies than requests")
        out[model] = dict(trials=len(group),
                          matched=sum(r["returned"] == r["expected"] for r in group),
                          passed=sum(r["verdict"] == "ok" for r in group),
                          reads=sum(len(r["tools"]) for r in group),
                          attempts=attempts[model], responses=len(usage),
                          prompt_tokens=sum(u["input"] for u in usage),
                          completion_tokens=sum(u["output"] for u in usage),
                          median_seconds=round(median(r["seconds"] for r in group),3))
    return out


def save(folder, dest):
    ref = load(folder/"reference.json")
    rows = [load(folder/f"{m}-{code}.json") for code in CASES for m in ENDPOINTS]
    attempts = dict.fromkeys(ENDPOINTS, 0)
    for line in (folder/"calls.txt").read_text(encoding="utf8").splitlines():
        _, model = line.split()
        attempts[model] += 1
    summary = validate(rows, ref, attempts)
    dest.mkdir(parents=True, exist_ok=True)
    for name, data in [("observations",ref), ("trials",rows), ("summary",summary)]:
        (dest/f"{name}.json").write_text(json.dumps(data,indent=2,ensure_ascii=True)+"\n",
                                         encoding="utf8",newline="\n")
    fields = ["ticket","model","expected","returned","format","verdict","tools","citations",
              "requests","prompt_tokens","completion_tokens","seconds","utc"]
    with (dest/"trials.csv").open("w", encoding="utf8", newline="") as f:
        writer = csv.DictWriter(f, fields, lineterminator="\n")
        writer.writeheader()
        for r in rows:
            line = {k:r.get(k) for k in fields}
            for key in ("tools","citations"):
                line[key] = " ".join(r[key])
            for key, field in [("input","prompt_tokens"),("output","completion_tokens")]:
                line[field] = sum(u[key] for u in r["usage"])
            writer.writerow(line)
    return summary


def verify(dest):
    summary = load(dest/"summary.json")
    attempts = {k:v["attempts"] for k,v in summary.items()}
    actual = validate(load(dest/"trials.json"), load(dest/"observations.json"), attempts)
    require(actual == summary, "Summary differs from trials")
    return actual


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, help="Completed private session directory to export")
    parser.add_argument("--out", type=Path, help="Export location or public folder to verify")
    args = parser.parse_args()
    if args.source:
        result = save(args.source,args.out or BASE/"runs"/"export")
    else:
        result = verify(args.out or BASE/"reports"/"live")
    print(json.dumps(result,indent=2))
