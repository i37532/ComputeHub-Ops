"""Compare GLM runs and replay each review decision offline."""
from __future__ import annotations
import argparse
import csv
from datetime import datetime
from io import StringIO
import json
from pathlib import Path
import math

from .audit import load, require, validate_reference
from .compare import BASELINE, verify_review
from .feedback import MAX_REQUESTS, MAX_REVIEWS, messages, problems, required
from .recover import CASES, MODEL, REPORT, THIRD, BASE, digest, safe_answer, score, version
from .live import protocol_id
from .runtime import TOOLS

# Commit 6f9ffe8 used the pre-fix hint priority. Bind that replay to its actual
# observations, original parameters and policy, never to a ticket or expected answer.
MEASURED_POLICY = "c999d07b601630c6734df82b886c662983c53062a718de79d4e1fcf456977da1"
MEASURED_INPUTS = "81630cadb4f24d03a7e45050b8e1fccda4b43843249d5f9dbf9b8b989448bb85"


def check_row(row, ref):
    archived = row["protocol"] == MEASURED_POLICY and protocol_id(ref) == MEASURED_INPUTS
    require(row["model"] == MODEL and (archived or row["protocol"] == version(ref)), "Protocol mismatch")
    validate_trace(row,ref,archived=archived)


def validate_trace(row,ref,*,archived=False,view=None,transform=None):
    """Reconstruct visible probes for review but always score against original reference data."""
    code = row["ticket"]
    visible = ref[code] if view is None else view(ref[code])
    require(set(row) == {"protocol","model","ticket","expected","attempts","usage","seconds","utc"},
            "Unexpected row fields")
    require(row["expected"] == CASES[code][1], "Label mismatch")
    require(datetime.fromisoformat(row["utc"]).isoformat(timespec="seconds") == row["utc"] and
            math.isfinite(row["seconds"]) and row["seconds"] >= 0, "Bad timing")
    require(1 <= len(row["usage"]) <= MAX_REQUESTS, "Invalid request count")
    for use in row["usage"]:
        require(set(use)=={"model","input","output"} and use["model"]==row["model"] and
                all(type(use[k]) is int and use[k]>=0 for k in ("input","output")), "Usage mismatch")
    history = row["attempts"]
    require(1 <= len(history) <= MAX_REVIEWS+1, "Retry limit")
    for i,a in enumerate(history):
        require(set(a) == {"answer","tools","status","requests","errors","grade","feedback_sha256"},
                "Unexpected attempt fields")
        require(a["status"] == "COMPLETED" and set(a["tools"]) <= set(TOOLS), "Unexpected tool or status")
        text = a["answer"]
        require(isinstance(text,str) and safe_answer(text)==text, "Free text withheld. Review before export.")
        obs = {name:visible[name] for name in a["tools"]}
        require(a["errors"] == problems(text,obs,archived=archived), "Inconsistent feedback")
        grade = score(text,code,a["tools"],a["status"],ref,legacy=False)
        require(grade == a["grade"], "Score mismatch")
        require(1 <= a["requests"] <= len(row["usage"]), "Attempt count mismatch")
        if i == 0:
            require(a["feedback_sha256"] is None, "Unexpected feedback before proposal")
        else:
            last = history[i-1]
            require(last["errors"] and a["requests"]==last["requests"]+1, "Spurious retry")
            before = {k:visible[k] for k in last["tools"]}
            planned = dict(before)
            expected_reads = list(last["tools"])
            while True:
                probe = next((k for k in required(planned) if k not in planned),None)
                if not probe:
                    break
                expected_reads.append(probe)
                planned[probe] = visible[probe]
            require(expected_reads == a["tools"], "Unexpected or repeated supplemental read")
            prompt = messages(last["answer"],before,obs,i,archived=archived)
            if transform is not None:
                prompt = transform(prompt)
            require(digest(prompt) == a["feedback_sha256"], "Review message mismatch")
    last = history[-1]
    require(last["requests"] == len(row["usage"]), "Missing usage")
    require(not last["errors"] or len(history)==MAX_REVIEWS+1 or last["requests"]==MAX_REQUESTS,
            "Stopped before exhausting review budget")


def compare(rows,ref,requests):
    earlier = verify_review()
    validate_reference(ref)
    require([r["ticket"] for r in rows]==list(CASES), "Missing or repeated ticket")
    require(len({r["protocol"] for r in rows})==1, "Mixed review policies")
    first = {r["ticket"]:r for r in load(BASELINE/"trials.json") if r["model"]==MODEL}
    second = {r["ticket"]:r for r in load(REPORT/"trials.json")}
    table = StringIO()
    writer = csv.writer(table,lineterminator="\n")
    writer.writerow(["ticket","expected","round1","round2","round3_initial","round3_feedback",
                     "round3_supplemental_reads","round3_final","round3_verdict","reviews","requests"])
    recovered,regressed,corrected,lost = [],[],[],[]
    for row in rows:
        check_row(row,ref)
        code = row["ticket"]
        start, end = row["attempts"][0], row["attempts"][-1]
        prior = second[code]["new_parser"]
        final_ok = end["grade"]["verdict"] == "ok"
        if (prior["verdict"] == "ok") != final_ok:
            (recovered if final_ok else regressed).append(code)
        if (start["grade"]["verdict"] == "ok") != final_ok:
            (corrected if final_ok else lost).append(code)
        writer.writerow([code,row["expected"],first[code]["returned"] or "unparsed",prior["cause"],
                         start["grade"]["cause"]," ".join(start["errors"]),
                         " ".join(end["tools"][len(start["tools"]):]),end["grade"]["cause"],
                         end["grade"]["verdict"],len(row["attempts"])-1,len(row["usage"])])
    usage = [u for r in rows for u in r["usage"]]
    require(type(requests) is int and len(usage)<=requests<=56, "Budget mismatch")
    def metrics(index):
        items = [r["attempts"][index] for r in rows]
        return dict(valid_cause=sum(a["grade"]["cause"] is not None for a in items),
                    matched=sum(a["grade"]["cause"]==r["expected"] for a,r in zip(items,rows)),
                    passed=sum(a["grade"]["verdict"]=="ok" for a in items),
                    reads=sum(len(a["tools"]) for a in items),
                    responses=sum(a["requests"] for a in items))
    summary = dict(model=MODEL,tickets=len(rows),
                   same_observations=earlier["same_observations"] and ref==load(REPORT/"observations.json"),
                   round1=earlier["before"],round2=earlier["after"],round3_initial=metrics(0),
                   round3=dict(**metrics(-1),attempts=requests,prompt_tokens=sum(u["input"] for u in usage),
                               completion_tokens=sum(u["output"] for u in usage)),
                   reviews=sum(len(r["attempts"])-1 for r in rows),
                   reviewed=[r["ticket"] for r in rows if len(r["attempts"])>1],
                   recovered_vs_round2=recovered,regressed_vs_round2=regressed,
                   fixed_within_round3=corrected,lost_within_round3=lost)
    return summary,table.getvalue()


def export(root,out):
    ref = load(root/"reference.json")
    folder = root/"glm-recovery"
    rows = [load(folder/f"{code}.json") for code in CASES]
    count = len((folder/"calls.txt").read_text(encoding="utf8").splitlines())
    summary,table = compare(rows,ref,count)
    out.mkdir(parents=True,exist_ok=True)
    for name,obj in (("observations",ref),("trials",rows),("summary",summary)):
        (out/f"{name}.json").write_text(json.dumps(obj,indent=2,ensure_ascii=True)+"\n",
                                        encoding="utf8",newline="\n")
    (out/"comparison.csv").write_text(table,encoding="utf8",newline="\n")
    return summary


def verify_three(out=THIRD):
    saved = load(out/"summary.json")
    actual,table = compare(load(out/"trials.json"),load(out/"observations.json"),saved["round3"]["attempts"])
    require(actual == saved and table == (out/"comparison.csv").read_text(encoding="utf8"),
            "Generated report mismatch")
    return actual


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source",type=Path,help="Third-round lab session directory")
    parser.add_argument("--out",type=Path,help="Destination or published folder to verify")
    args = parser.parse_args()
    result = (export(args.source,args.out or BASE/"runs"/"three-rounds")
              if args.source else verify_three(args.out or THIRD))
    print(json.dumps(result,indent=2))
