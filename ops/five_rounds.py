"""Only the offline scorer opens the new labels. Rebuild every boundary and both splits."""
from __future__ import annotations
import argparse
import csv
import hashlib
from datetime import datetime
from io import StringIO
import json
import math
from pathlib import Path

from .answers import parse_answer
from .audit import SCHEMA, load, require, validate_reference
from .compare import BASELINE
from .feedback import required, MAX_REVIEWS, MAX_REQUESTS
from .fifth import BASE, CASES, HOLDOUT, CODES, ENDPOINTS, FIFTH, FOURTH, ORDER, protocol
from .fifth_policy import issues, review_prompt
from .four_rounds import verify_four
from .freshness import present
from .recheck import MODEL, REPORT, safe_answer, score
from .recover import THIRD,digest
from .runtime import TITLES, TOOLS
from .skills import supports
from .matrix import figure


def labels():
    file = "data/holdout-truth.json"
    expected = load(BASE/file)
    lock = load(BASE/"data/round5-lock.json")
    require(set(expected)==set(HOLDOUT) and set(expected.values())<=set(TITLES),"Unexpected label")
    require(hashlib.sha256((BASE/file).read_text(encoding="utf8").encode()).hexdigest()
            ==lock["fixtures"][file],"Independent answer file changed")
    return {k:v[1] for k,v in CASES.items()} | expected


def observations(ref):
    require(set(ref)==set(CODES),"Incomplete observations")
    validate_reference({c:ref[c] for c in CASES})
    specs = load(BASE/"lab/src/test/resources/held-out.json")
    require([s["id"] for s in specs]==list(HOLDOUT),"Unexpected fixtures")
    unique = {digest(ref[c]) for c in CASES}
    for s in specs:
        row = ref[s["id"]]
        require(set(row)==set(TOOLS) and digest(row) not in unique,"Duplicated inputs")
        unique.add(digest(row))
        for name,data in row.items():
            if s["hideRepair"] and name=="compensation":
                require(data=={"unavailable":True},"Missing compensation mask")
                continue
            fields = SCHEMA[name]
            require(set(data)==set(fields) and all(type(data[k]) is t for k,t in fields.items()),"Bad probe")
        done = s["mode"] in ("normal","duplicate")
        consumed = s["mode"]!="queued"
        persisted = s["prior"] + int(done)
        db = s["capacity"]-persisted
        loaded = s["capacity"]+s["surplus"]
        cache = loaded-s["prior"]-1-s["tail"]
        require(row["stock"]==dict(orderCount=persisted,distinctTenants=persisted,consistent=cache==db,
                dbAvailableStock=db,redisStock=cache),"Real stock differs from injected conditions")
        require(row["warmup"]==dict(loaded=loaded,dbAtLoad=s["capacity"]),"Initialization mismatch")
        require(row["order"]==dict(http=200 if done else 404,status="CONFIRMED" if done else "NOT_FOUND"),
                "Order mismatch")
        require(row["delivery"]==dict(ageSec=s["age"],sampleAgeSec=s["sample"],acked=consumed,
                pending=s["tail"]+int(not consumed)),"Offset mismatch")
        if not s["hideRepair"]:
            require(row["compensation"]["pendingForOrder"]==(s["mode"]=="rollback"),"Repair mismatch")


def grade(code,text,names,status,ref,target):
    """The same label, proof and coverage criteria as rounds 1–4, including UNKNOWN."""
    parsed = parse_answer(text)
    proof = list(parsed.evidence)
    obs = {k:ref[code][k] for k in names}
    must = {"order","stock"}
    if target=="WARMUP_DRIFT":
        must.add("warmup")
    if target in {"IN_FLIGHT","DELIVERY_DELAY","PERSIST_FAILED","UNKNOWN"}:
        must.update(["delivery","compensation"])
    if status!="COMPLETED":
        verdict = "not_completed"
    elif parsed.error or not supports(parsed.cause,obs,proof):
        verdict = "invalid_or_unsupported"
    elif parsed.cause!=target:
        verdict = "wrong_cause"
    elif not must<=set(proof)<=set(names):
        verdict = "incomplete_evidence"
    else:
        verdict = "ok"
    result = dict(encoding=parsed.encoding,cause=parsed.cause,error=parsed.error,citations=proof,verdict=verdict)
    if code in CASES:
        require(result==score(text,code,names,status,ref,legacy=False),"Grader differs from historical scorer")
    return result


def evaluate(row,ref,key,target):
    require(set(row)=={"protocol","model","ticket","attempts","forwarded","usage","seconds","utc"}
            and row["protocol"]==key,"Unknown trial or protocol")
    code = row["ticket"]
    view = present(ref[code])
    history = row["attempts"]
    require(1<=len(row["usage"])<=MAX_REQUESTS and 1<=len(history)<=MAX_REVIEWS+1,"Budget mismatch")
    require(datetime.fromisoformat(row["utc"]).isoformat(timespec="seconds")==row["utc"]
            and math.isfinite(row["seconds"]) and row["seconds"]>=0,"Bad clock")
    for u in row["usage"]:
        require(set(u)=={"model","input","output"} and u["model"]==row["model"] and
                all(type(u[k]) is int and u[k]>=0 for k in ("input","output")),"Usage mismatch")
    trace = row["forwarded"]
    require(len(trace)==history[0]["requests"] and trace[0]["tools"]==[]
            and trace[-1]["tools"]==history[0]["tools"],"Incomplete harness boundary")
    prefix=[]
    for entry in trace:
        names=entry["tools"]
        require(names[:len(prefix)]==prefix and set(names)<=set(TOOLS),"Changed tool sequence")
        require(entry==dict(tools=names,values=digest([view[k] for k in names])),"Tool values mismatch")
        prefix=names
    results=[]
    for i,a in enumerate(history):
        require(set(a)=={"answer","tools","status","requests","errors","feedback_sha256"} and
                set(a["tools"])<=set(TOOLS) and a["status"]=="COMPLETED","Unexpected attempt")
        # The logger discarded free text outside its allow-list. We can replay a
        # format-only failure's control flow, but cannot recover its raw text.
        if a["answer"] is None:
            require(i==0 and len(history)>1 and "format" in a["errors"],
                    "Unverifiable missing answer")
        else:
            require(isinstance(a["answer"],str) and safe_answer(a["answer"])==a["answer"],
                    "Unsafe public answer")
        obs = {k:view[k] for k in a["tools"]}
        require(a["errors"]==issues(a["answer"],obs),"Incorrect feedback reason")
        if i:
            last = history[i-1]
            require(last["errors"] and a["requests"]==last["requests"]+1,"Unnecessary retry")
            before={k:view[k] for k in last["tools"]}
            planned=dict(before)
            reads=list(last["tools"])
            while True:
                name=next((n for n in required(planned) if n not in planned),None)
                if not name:
                    break
                reads.append(name)
                planned[name]=view[name]
            require(reads==a["tools"],"Unjustified read")
            require(digest(review_prompt(last["answer"],before,obs,i))==a["feedback_sha256"],"Prompt mismatch")
        else:
            require(a["feedback_sha256"] is None,"Spurious first feedback")
        result=grade(code,a["answer"],a["tools"],a["status"],ref,target)
        if a["answer"] is None:
            require(result["verdict"]=="invalid_or_unsupported","Missing answer passed")
            result.update(encoding="withheld",error="format_text_not_retained")
        results.append(result)
    last=history[-1]
    require(last["requests"]==len(row["usage"]) and (not last["errors"] or
            len(history)==MAX_REVIEWS+1 or last["requests"]==MAX_REQUESTS),"Lost attempt")
    return results


def aggregate(batch):
    traces = [r["attempts"] for r,g in batch]
    uses = [u for r,g in batch for u in r["usage"]]
    return dict(tickets=len(batch),initial=sum(g[0]["verdict"]=="ok" for r,g in batch),
                withheld_initial=sum(r["attempts"][0]["answer"] is None for r,g in batch),
                matched=sum(g[-1]["cause"]==r["expected"] for r,g in batch),
                passed=sum(g[-1]["verdict"]=="ok" for r,g in batch),
                failures=[r["ticket"] for r,g in batch if g[-1]["verdict"]!="ok"],
                reads=sum(len(h[-1]["tools"]) for h in traces),
                reviews=sum(len(h)-1 for h in traces),responses=len(uses),
                input_tokens=sum(u["input"] for u in uses),output_tokens=sum(u["output"] for u in uses),
                harness_requests=sum(len(r["forwarded"]) for r,g in batch),
                harness_replies_checked=sum(len(e["tools"]) for r,g in batch for e in r["forwarded"]))


def compare(rows,ref,attempts):
    key = protocol(ref)
    observations(ref)
    require([(r["ticket"],r["model"]) for r in rows]==[(c,m) for c in CODES for m in ENDPOINTS],
            "Missing or repeated ticket/model")
    require(set(attempts)==set(ENDPOINTS),"Bad models")
    older = verify_four()
    gold = labels()
    prior = {(r["model"],r["ticket"]):r for r in load(BASELINE/"trials.json")}
    second = {r["ticket"]:r["new_parser"] for r in load(REPORT/"trials.json")}
    third = {r["ticket"]:r["attempts"][-1]["grade"] for r in load(THIRD/"trials.json")}
    fourth = {(r["model"],r["ticket"]):r["attempts"][-1]["grade"] for r in load(FOURTH/"trials.json")}
    raw4 = load(FOURTH/"observations.json")
    differences = {c:[k for k in raw4[c] if raw4[c][k]!=ref[c][k]] for c in CASES if raw4[c]!=ref[c]}
    table=StringIO()
    csvout=csv.writer(table,lineterminator="\n")
    csvout.writerow(["model","split","ticket","expected","r1","r2","r3","r4",
                     "r1_verdict","r2_verdict","r3_verdict","r4_verdict","r5_first","r5_final",
                     "r5_verdict","reads","reviews","responses","harness_requests"])
    grouped={m:{"regression":[],"holdout":[]} for m in ENDPOINTS}
    results=[]
    for row in rows:
        m,code=row["model"],row["ticket"]
        g=evaluate(row,ref,key,gold[code])
        split="regression" if code in CASES else "holdout"
        grouped[m][split].append((dict(row,expected=gold[code]),g))
        results.append(dict(ticket=code,model=m,split=split,expected=gold[code],grades=g))
        history=[""]*4
        verdicts=[""]*4
        if code in CASES:
            history[0]=prior[m,code]["returned"] or "unparsed"
            verdicts[0]=prior[m,code]["verdict"]
            if m==MODEL:
                history[1:3]=[second[code]["cause"],third[code]["cause"]]
                verdicts[1:3]=[second[code]["verdict"],third[code]["verdict"]]
            history[3]=fourth[m,code]["cause"]
            verdicts[3]=fourth[m,code]["verdict"]
        csvout.writerow([m,split,code,gold[code],*history,*verdicts,g[0]["cause"],g[-1]["cause"],g[-1]["verdict"],
                         len(row["attempts"][-1]["tools"]),len(g)-1,len(row["usage"]),len(row["forwarded"])])
    overview={}
    for m,groups in grouped.items():
        s={split:aggregate(batch) for split,batch in groups.items()}
        require(type(attempts[m]) is int and sum(b["responses"] for b in s.values())<=attempts[m]<=112,
                "Bad request total")
        old_fail=set(older["models"][m]["round4"]["failures"])
        now=set(s["regression"]["failures"])
        previous=[older["models"][m]["round"+str(i)] for i in range(1,5)]
        overview[m]=dict(rounds_1_to_4=[x["passed"] if x else None for x in previous],
                         round5=s,attempts=attempts[m],recovered=sorted(old_fail-now),regressed=sorted(now-old_fail))
    meta=dict(protocol=key,order=ORDER,changes_vs_round4=differences,models=overview)
    return meta,results,table.getvalue()


def request_counts(ledger):
    """Include interrupted sessions, even where no ticket result was written."""
    require(set(ledger)==set(ENDPOINTS),"Incomplete request log")
    for m,stamps in ledger.items():
        require(type(stamps) is list and sorted(stamps)==stamps,"Request order mismatch")
        for stamp in stamps:
            dt=datetime.fromisoformat(stamp)
            require(dt.isoformat(timespec="seconds")==stamp and stamp.endswith("+00:00"),"Invalid timestamp")
    return {m:len(stamps) for m,stamps in ledger.items()}


def export(source,out):
    ref=load(source/"reference.json")
    folder=source/"round5"
    rows=[load(folder/m/f"{code}.json") for code in CODES for m in ENDPOINTS]
    ledger={m:[] for m in ENDPOINTS}
    for m in ENDPOINTS:
        for line in (folder/m/"calls.txt").read_text(encoding="utf8").splitlines():
            stamp,model=line.split()
            require(model==m,"Unexpected request model")
            ledger[m].append(stamp)
    summary,grades,table=compare(rows,ref,request_counts(ledger))
    out.mkdir(exist_ok=True,parents=True)
    for name,data in [("summary",summary),("grades",grades),("observations",ref),("trials",rows),
                      ("requests",ledger)]:
        (out/f"{name}.json").write_text(json.dumps(data,indent=2,ensure_ascii=True)+"\n",
                                        encoding="utf8",newline="\n")
    (out/"comparison.csv").write_text(table,encoding="utf8",newline="\n")
    (out/"matrix.svg").write_text(figure(table),encoding="utf8",newline="\n")
    return summary


def verify_five(out=FIFTH):
    saved=load(out/"summary.json")
    counts=request_counts(load(out/"requests.json"))
    summary,grades,table=compare(load(out/"trials.json"),load(out/"observations.json"),counts)
    require(summary==saved and grades==load(out/"grades.json") and figure(table)==(out/"matrix.svg").read_text(encoding="utf8")
            and table==(out/"comparison.csv").read_text(encoding="utf8"),"Report mismatch")
    return summary


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source",type=Path,help="Completed session directory")
    parser.add_argument("--out",type=Path,help="Output folder, or published folder to verify")
    args=parser.parse_args()
    result=export(args.source,args.out or BASE/"runs"/"five-rounds") if args.source else verify_five(args.out or FIFTH)
    print(json.dumps(result,indent=2))
