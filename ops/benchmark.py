"""Frozen splits, independently labelled Spring MVC scenarios and AgentHarbor's actual gate."""
from __future__ import annotations
import hashlib
import json
from pathlib import Path

from .agent import diagnose
from .runtime import BASE, Ticket, encode, gate
from .skills import propose, SOURCE
from .history import casebook, compare


def load_cases(folder):
    rows = json.loads((folder / "observations.json").read_text(encoding="utf8"))
    ids = [r["id"] for r in rows]
    if not rows or len(set(ids)) != len(ids):
        raise ValueError("Empty data or repeated ticket")
    for r in rows:
        if set(r) - {"orderNo","packageId","id","order","stock","warmup","delivery","compensation"}:
            raise ValueError("Only allowlisted fields in tool data")
    return rows


def grade(row, truth, report):
    # Compare against the Java lab injection, never the planner's rationale.
    checks = {e["tool"]:e["data"] for e in report["events"]}
    cites = set(report["evidence"])
    integrity = all(k in checks and checks[k] == (row.get(k) or {"unavailable":True}) for k in cites)
    expected = truth["expected"]
    if expected in {"PERSIST_FAILED","IN_FLIGHT","DELIVERY_DELAY"}:
        integrity &= {"delivery","compensation"} <= cites
    if expected == "WARMUP_DRIFT":
        integrity &= "warmup" in cites
    if expected == "UNKNOWN":
        integrity &= "delivery" in cites
    passes = report["verified"] and integrity and report["cause"] == expected
    return dict(task_id=row["id"], task_hash=hashlib.sha256(encode(row).encode()).hexdigest(),
                packageId=row["packageId"], expected=expected, injection=truth["injection"],
                split=truth["split"], observed=checks, model=report["policy"], provider="offline",
                trial=1, expected_trials=1, passed=passes, prompt_tokens=0,
                reason=("actor_error" if report["status"]!="COMPLETED" else
                        "ok" if passes else "unverified" if not integrity or not report["verified"] else "wrong"),
                l2={"violations":int(any(k not in SOURCE.values() for k in checks))}, **report)


async def evaluate(data=BASE/"data"):
    rows = load_cases(data)
    labels = json.loads((data/"truth.json").read_text(encoding="utf8"))
    if set(labels) != {x["id"] for x in rows} or {x["split"] for x in labels.values()} != {
        "dev","regression","holdout"}:
        raise ValueError("Missing labels or unexpected splits")

    async def batch(bucket, rules, explore=False):
        results = []
        for r in rows:
            truth = labels[r["id"]]
            if truth["split"] in bucket:
                run = await diagnose(Ticket(r), rules, explore=explore)
                results.append(grade(r, truth, run))
        return results

    # Labeled developer investigations get the full five probes. Validation and test never train.
    investigations = await batch({"dev"}, [], True)
    rules = propose(investigations)
    base = await batch({"dev","regression"}, [])
    candidate = await batch({"dev","regression"}, rules)
    verdict = gate(base, candidate)
    active = rules if verdict["accepted"] else []
    base.extend(await batch({"holdout"}, []))
    chosen = candidate if verdict["accepted"] else list(base[:len(candidate)])
    chosen.extend(await batch({"holdout"}, active))
    summary = {}
    for split in ("dev","regression","holdout"):
        b = [r for r in base if r["split"]==split]
        a = [r for r in chosen if r["split"]==split]
        summary[split] = {"n":len(a), "before":sum(r["passed"] for r in b),
                          "after":sum(r["passed"] for r in a), "correct_before":sum(r["cause"]==r["expected"] for r in b),
                          "correct_after":sum(r["cause"]==r["expected"] for r in a),
                          "tools_before":sum(len(r["events"]) for r in b),
                          "tools_after":sum(len(r["events"]) for r in a)}
    # Matched evidence budget control. Same rules, all five tools instead of lazy queries.
    exhaustive = await batch({"holdout"}, active, True)
    book = casebook(investigations)
    for item in chosen:
        item["related"] = compare(item["observed"],[b for b in book if b["ref"]!=item["task_id"]])
    return {"summary":summary, "gate":verdict, "proposed":rules, "active":active,
            "exhaustive":exhaustive,"memory":book,
            "baseline":base,"chosen":chosen, "training":[r["task_id"] for r in investigations]}
