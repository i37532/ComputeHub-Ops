"""Export a GLM follow-up run or re-score published replies without network access."""
import argparse
import csv
from datetime import datetime
from io import StringIO
import json
import math
from pathlib import Path

from .audit import load, require, validate_reference, verify
from .live import BASE, CASES, protocol_id
from .recheck import MODEL, REPORT, safe_answer, score
from .runtime import TOOLS


BASELINE = BASE / "reports" / "live"


def review(rows, ref, attempts):
    """Rebuild both verdicts using the same exact reply and the observed read set."""
    validate_reference(ref)
    first = verify(BASELINE)[MODEL]
    old = {r["ticket"]:r for r in load(BASELINE/"trials.json") if r["model"] == MODEL}
    require([r["ticket"] for r in rows] == list(CASES), "Expected one ordered row per case")
    table = StringIO()
    writer = csv.writer(table,lineterminator="\n")
    writer.writerow(["ticket","expected","before_cause","before_verdict","after_cause",
                     "after_verdict","old_parser_on_after","before_reads","after_reads",
                     "before_requests","after_requests","tools_after"])
    for r in rows:
        code = r["ticket"]
        require(set(r) == {"protocol","model","ticket","expected","tools","usage","seconds","utc",
                           "status","finish","answer","old_parser","new_parser"}, "Unexpected trial fields")
        require(r["protocol"] == protocol_id(ref) and r["model"] == MODEL and
                r["expected"] == CASES[code][1], "Changed inputs")
        require(set(r["tools"]) <= set(TOOLS) and r["status"] == "COMPLETED" and
                r["finish"] == "stop", "This exporter requires completed conversations")
        require(datetime.fromisoformat(r["utc"]).isoformat(timespec="seconds") == r["utc"]
                and math.isfinite(r["seconds"]) and r["seconds"] >= 0, "Timing mismatch")
        require(isinstance(r["answer"],str) and safe_answer(r["answer"]) == r["answer"],
                "Free text withheld. Inspect the local record before publishing.")
        for k in ("old_parser","new_parser"):
            actual = score(r["answer"],code,r["tools"],r["status"],ref,legacy=k=="old_parser")
            require(r[k] == actual, "Verdict differs from replay")
        require(1 <= len(r["usage"]) <= 7, "Bad request count")
        for u in r["usage"]:
            require(set(u) == {"model","input","output"} and u["model"] == MODEL and
                    all(type(u[key]) is int and u[key] >= 0 for key in ("input","output")), "Usage mismatch")
        before, after = old[code], r["new_parser"]
        writer.writerow([code,r["expected"],before["returned"],before["verdict"],after["cause"],
                         after["verdict"],r["old_parser"]["verdict"],len(before["tools"]),
                         len(r["tools"]),before["requests"],len(r["usage"])," ".join(r["tools"])])
    usage = [u for r in rows for u in r["usage"]]
    require(type(attempts) is int and len(usage) <= attempts <= 56, "Attempt count mismatch")
    summary = {
        "model":MODEL, "tickets":len(rows),
        "same_observations":ref == load(BASELINE/"observations.json"),
        "before_protocol":old["R01"]["protocol"], "after_protocol":protocol_id(ref),
        "before":dict(valid_cause=sum(r["returned"] is not None for r in old.values()),
                      **{k:v for k,v in first.items() if k not in ("median_seconds","trials")}),
        "after":dict(valid_cause=sum(r["new_parser"]["cause"] is not None for r in rows),
                     matched=sum(r["new_parser"]["cause"] == r["expected"] for r in rows),
                     passed=sum(r["new_parser"]["verdict"] == "ok" for r in rows),
                     reads=sum(len(r["tools"]) for r in rows), attempts=attempts, responses=len(usage),
                     prompt_tokens=sum(u["input"] for u in usage), completion_tokens=sum(u["output"] for u in usage)),
        "after_with_old_parser":dict(valid_cause=sum(r["old_parser"]["cause"] is not None for r in rows),
                                     passed=sum(r["old_parser"]["verdict"] == "ok" for r in rows))
    }
    return summary, table.getvalue()


def export(folder, out):
    ref = load(folder/"reference.json")
    data = folder/"glm-recheck"
    rows = [load(data/f"{code}.json") for code in CASES]
    attempts = len((data/"calls.txt").read_text(encoding="utf8").splitlines())
    summary, table = review(rows,ref,attempts)
    out.mkdir(parents=True,exist_ok=True)
    for stem, obj in (("observations",ref),("trials",rows),("summary",summary)):
        (out/f"{stem}.json").write_text(json.dumps(obj,indent=2,ensure_ascii=True)+"\n",
                                        encoding="utf8", newline="\n")
    (out/"comparison.csv").write_text(table,encoding="utf8",newline="\n")
    return summary


def verify_review(out=REPORT):
    saved = load(out/"summary.json")
    actual, table = review(load(out/"trials.json"),load(out/"observations.json"),saved["after"]["attempts"])
    require(saved == actual and table == (out/"comparison.csv").read_text(encoding="utf8"),
            "Derived files differ from per-ticket records")
    return actual


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source",type=Path,help="Completed lab session folder")
    parser.add_argument("--out",type=Path,help="Destination for a new export, or an existing report to audit")
    args = parser.parse_args()
    if args.source:
        summary = export(args.source,args.out or BASE/"runs"/"comparison")
    else:
        summary = verify_review(args.out or REPORT)
    print(json.dumps(summary,indent=2))
