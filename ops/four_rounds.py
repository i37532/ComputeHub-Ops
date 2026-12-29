"""Audit the paired run and compare all measured rounds. No provider access."""
from __future__ import annotations
import argparse
import csv
from io import StringIO
import json
from pathlib import Path

from .audit import load, require, validate_reference, verify
from .compare import BASELINE
from .fourth import BASE, CASES, ENDPOINTS, FOURTH, THIRD, freshness, protocol
from .recover import MODEL, REPORT
from .three_rounds import validate_trace, verify_three
from .feedback import messages
from .recover import digest


def aggregate(group, requests):
    usage = [u for r in group for u in r["usage"]]
    require(type(requests) is int and len(usage) <= requests <= 112, "Bad request count")
    last = [r["attempts"][-1] for r in group]
    first = [r["attempts"][0] for r in group]
    return dict(valid_cause=sum(a["grade"]["cause"] is not None for a in last),
                matched=sum(a["grade"]["cause"]==r["expected"] for a,r in zip(last,group)),
                passed=sum(a["grade"]["verdict"]=="ok" for a in last),
                initial_passed=sum(a["grade"]["verdict"]=="ok" for a in first),
                reviews=sum(len(r["attempts"])-1 for r in group),
                reads=sum(len(a["tools"]) for a in last),
                attempts=requests,responses=len(usage),
                prompt_tokens=sum(u["input"] for u in usage),completion_tokens=sum(u["output"] for u in usage),
                failures=[r["ticket"] for r,a in zip(group,last) if a["grade"]["verdict"]!="ok"])


def compare(rows,ref,requests):
    validate_reference(ref)
    old = verify_three()
    one = verify(BASELINE)
    first = {(r["model"],r["ticket"]):r for r in load(BASELINE/"trials.json")}
    second = {r["ticket"]:r["new_parser"] for r in load(REPORT/"trials.json")}
    third = {r["ticket"]:r["attempts"][-1]["grade"] for r in load(THIRD/"trials.json")}
    require([(r["ticket"],r["model"]) for r in rows] == [(c,m) for c in CASES for m in ENDPOINTS],
            "Missing, duplicated or unexpected ticket/model")
    require(set(requests)==set(ENDPOINTS) and sum(requests.values())<=112,"Request budget")
    table = StringIO()
    writer = csv.writer(table,lineterminator="\n")
    writer.writerow(["model","ticket","expected","r1_cause","r1_pass","r2_cause","r2_pass",
                     "r3_cause","r3_pass","r4_initial","r4_final","r4_pass","reviews","requests","reads"])
    fingerprint = protocol(ref)
    for r in rows:
        require(r["protocol"]==fingerprint, "Input protocol changed")
        validate_trace(r,ref,view=freshness.present,transform=freshness.review_messages)
        m,code = r["model"],r["ticket"]
        initial = first[m,code]
        middle = []
        for prev in (second[code],third[code]):
            middle += [prev["cause"],int(prev["verdict"]=="ok")] if m==MODEL else ["",""]
        proposal = r["attempts"][0]["grade"]
        final = r["attempts"][-1]
        writer.writerow([m,code,r["expected"],initial["returned"] or "unparsed",
                         int(initial["verdict"]=="ok"),*middle,proposal["cause"],final["grade"]["cause"],
                         int(final["grade"]["verdict"]=="ok"),len(r["attempts"])-1,len(r["usage"]),len(final["tools"])])
    by_model = {}
    for m in ENDPOINTS:
        initial = dict(one[m])
        initial["valid_cause"] = sum(first[m,c]["returned"] is not None for c in CASES)
        group = [r for r in rows if r["model"]==m]
        prior = {c for c in CASES if (third[c] if m==MODEL else first[m,c])["verdict"]=="ok"}
        passed = {r["ticket"] for r in group if r["attempts"][-1]["grade"]["verdict"]=="ok"}
        abstained = [r["ticket"] for r in group if r["attempts"][-1]["grade"]["cause"]=="UNKNOWN"]
        by_model[m] = dict(round1=initial, round2=old["round2"] if m==MODEL else None,
                           round3=old["round3"] if m==MODEL else None,
                           round4=aggregate(group,requests[m]),
                           changes=dict(previous_round=3 if m==MODEL else 1,
                                        recovered=sorted(passed-prior),regressed=sorted(prior-passed),
                                        abstained=abstained,unsupported_abstentions=sorted(set(abstained)-passed)))
    views = {c:freshness.present(obs) for c,obs in ref.items()}
    changes = {c:[k for k in ref[c] if ref[c][k]!=views[c][k]] for c in ref}
    summary = dict(tickets=len(CASES),same_raw_observations=old["same_observations"] and
                   ref==load(THIRD/"observations.json"),changed_fields={c:v for c,v in changes.items() if v},
                   models=by_model)
    return summary,table.getvalue(),views


def export(source,out):
    folder = source/"paired-freshness"
    ref = load(source/"reference.json")
    rows = [load(folder/f"{m}-{code}.json") for code in CASES for m in ENDPOINTS]
    requests = dict.fromkeys(ENDPOINTS,0)
    for line in (folder/"calls.txt").read_text(encoding="utf8").splitlines():
        _,m = line.split()
        requests[m]+=1
    summary,table,views = compare(rows,ref,requests)
    out.mkdir(parents=True,exist_ok=True)
    for file,value in (("trials",rows),("observations",ref),("tool_views",views),("summary",summary)):
        (out/f"{file}.json").write_text(json.dumps(value,indent=2,ensure_ascii=True)+"\n",
                                       encoding="utf8",newline="\n")
    (out/"comparison.csv").write_text(table,encoding="utf8",newline="\n")
    return summary


def verify_four(out=FOURTH):
    stored = load(out/"summary.json")
    attempts = {k:entry["round4"]["attempts"] for k,entry in stored["models"].items()}
    actual,table,views = compare(load(out/"trials.json"),load(out/"observations.json"),attempts)
    require(actual==stored and table==(out/"comparison.csv").read_text(encoding="utf8") and
            views==load(out/"tool_views.json"),"Derived artifacts differ from replay")
    return actual


def explain(code,out=FOURTH):
    """Reconstruct only verified, synthetic per-ticket feedback for local inspection."""
    verify_four(out)
    result = []
    for folder,is_current in [(THIRD,False),(out,True)]:
        raw = load(folder/"observations.json")[code]
        view = freshness.present(raw) if is_current else raw
        for row in load(folder/"trials.json"):
            if row["ticket"] != code:
                continue
            steps = []
            for i,a in enumerate(row["attempts"]):
                obs = {k:view[k] for k in a["tools"]}
                detail = dict(answer=a["grade"]["cause"],verdict=a["grade"]["verdict"],
                              delivery_seen=obs.get("delivery"),problems=a["errors"])
                if i:
                    prev = row["attempts"][i-1]
                    old = {k:view[k] for k in prev["tools"]}
                    prompt = messages(prev["answer"],old,obs,i,archived=not is_current)
                    if is_current:
                        prompt = freshness.review_messages(prompt)
                    require(digest(prompt)==a["feedback_sha256"],"Unverified prompt")
                    detail["review_context"] = prompt[1]["content"]
                steps.append(detail)
            result.append(dict(round=4 if is_current else 3,model=row["model"],steps=steps))
    return dict(ticket=code,traces=result)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--source",type=Path,help="Completed session directory to export")
    mode.add_argument("--explain",choices=CASES,help="Inspect verified review contexts offline")
    parser.add_argument("--out",type=Path,help="Destination or published folder to verify")
    args=parser.parse_args()
    if args.explain:
        result = explain(args.explain,args.out or FOURTH)
    elif args.source:
        result = export(args.source,args.out or BASE/"runs"/"four-rounds")
    else:
        result = verify_four(args.out or FOURTH)
    print(json.dumps(result,indent=2,ensure_ascii=False))
