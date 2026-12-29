"""Supervised induction of small, auditable diagnostic rules. No code generation."""
from itertools import combinations

# Atom -> observation required. No package, ticket ID, tenant or literal stock counts.
SOURCE = {
    "matched": "order", "missing": "order", "lower": "stock", "higher": "stock",
    "ack": "delivery", "pending": "delivery", "old": "delivery", "recent": "delivery",
    "compensating": "compensation", "clean": "compensation", "load_gap": "warmup"
}

def facts(obs):
    result = set()
    order, stock = obs.get("order", {}), obs.get("stock", {})
    if order.get("status") == "CONFIRMED" and order.get("http") == 200:
        result.add("matched")
    if order.get("http") == 404 and order.get("status") == "NOT_FOUND":
        result.add("missing")
    a, b = stock.get("redisStock"), stock.get("dbAvailableStock")
    if type(a) is int and type(b) is int and min(a, b) >= 0 and a != b:
        result.add("lower" if a < b else "higher")
    q, c, w = (obs.get(k, {}) for k in ("delivery", "compensation", "warmup"))
    # Diagnostic policy, in seconds. Missing / stale readings never imply an empty queue.
    if 0 <= q.get("sampleAgeSec", -1) <= 10:
        if q.get("acked") is True:
            result.add("ack")
        if q.get("acked") is False and q.get("pending", 0) > 0:
            result.add("pending")
        if q.get("ageSec", -1) >= 0:
            result.add("old" if q["ageSec"] > 30 else "recent")
    if c.get("pendingForOrder") is True:
        result.add("compensating")
    if c.get("pendingForOrder") is False:
        result.add("clean")
    if "loaded" in w and "dbAtLoad" in w and w["loaded"] != w["dbAtLoad"]:
        result.add("load_gap")
    return result


# Required evidence for a claim. These guards are not learned, and the learner cannot
# add new predicates, consume labels at inference time or inject arbitrary instructions.
PROOF = {
    "CONFIRMED": {"matched"},
    "IN_FLIGHT": {"missing", "pending", "recent", "clean"},
    "DELIVERY_DELAY": {"missing", "pending", "old", "clean"},
    "PERSIST_FAILED": {"missing", "ack", "compensating"},
    "WARMUP_DRIFT": {"load_gap", "matched"},
    "UNKNOWN": set()
}

def supports(cause, obs, cites):
    if cause not in PROOF or not {"order","stock"} <= set(cites) <= set(obs):
        return False
    if cause == "UNKNOWN":
        return True
    f = facts({k: obs[k] for k in cites})
    if not PROOF[cause] <= f:
        return False
    if cause == "CONFIRMED" and ({"load_gap","higher"} & facts(obs) or
                                  "dbAvailableStock" not in obs["stock"]):
        return False
    if cause in {"DELIVERY_DELAY","IN_FLIGHT","PERSIST_FAILED"} and "lower" not in f:
        return False
    if cause == "WARMUP_DRIFT" and "higher" not in f:
        return False
    return True


def propose(examples):
    """Mine high-precision conjunctions from labelled development failures only.

    A novel rule must cover two distinct packages, add a second signal beyond
    order status, and have no counterexample anywhere on the development split.
    """
    if any(x["split"] != "dev" for x in examples):
        raise ValueError("Only development cases may propose skills")
    rules = []
    for target in sorted({x["expected"] for x in examples if not x["passed"]} - {"UNKNOWN"}):
        rows = [x for x in examples if x["expected"] == target]
        common = set.intersection(*(facts(x["observed"]) for x in rows))
        for length in range(2, len(common)+1):
            found = False
            for items in combinations(sorted(common), length):
                atoms = set(items)
                # Select separators without consulting the verifier's class-to-proof map.
                if not atoms.intersection({"matched","missing"}):
                    continue
                if not atoms.intersection({"lower","higher"}):
                    continue
                if not atoms.intersection({"old","recent","compensating","load_gap"}):
                    continue
                match = [r for r in examples if atoms <= facts(r["observed"])]
                if len({r["packageId"] for r in match}) < 2 or any(r["expected"] != target for r in match):
                    continue
                rules.append({"when":list(items), "then":target, "support":len(match)})
                found = True
                break
            if found:
                break
    return rules


def decide(obs, rules):
    f = facts(obs)
    for r in rules:
        if set(r["when"]) <= f:
            return r["then"]
    return "CONFIRMED" if "matched" in f else "UNKNOWN"


def next_probe(obs, rules, explore=False):
    for name in ("order","stock"):
        if name not in obs:
            return name
    f = facts(obs)
    if explore:
        pending = {"delivery","compensation","warmup"}
    else:
        pending = set()
        for r in rules:
            if all(SOURCE[a] not in obs or a in f for a in r["when"]):
                pending.update(SOURCE[a] for a in r["when"])
        if pending.intersection({"delivery","compensation"}):
            pending.update({"delivery","compensation"})
    return next((k for k in ("delivery","compensation","warmup") if k in pending and k not in obs), None)
