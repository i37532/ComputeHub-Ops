"""Run with python -m ops --help, from the repository root."""
import argparse
import asyncio
import json
from pathlib import Path

from .agent import diagnose
from .runtime import BASE, Ticket, LocalQuota, Compatible, TITLES, ADVICE
from .benchmark import evaluate, load_cases
from .report import render
from .history import compare,traces


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2)+"\n",encoding="utf8")


async def main():
    parser = argparse.ArgumentParser(description="ComputeHub-Ops / read-only ticket diagnosis")
    sub = parser.add_subparsers(required=True, dest="command")
    bench = sub.add_parser("benchmark", help="offline, 32-case paired replay and gate")
    bench.add_argument("--data", type=Path, default=BASE/"data")
    bench.add_argument("--out", type=Path, default=BASE/"runs"/"demo")
    replay = sub.add_parser("case", help="diagnose one lab ticket, without reading labels")
    replay.add_argument("id")
    local = sub.add_parser("inspect", help="GET a single ticket from local ComputeHub")
    local.add_argument("--port", required=True, type=int)
    local.add_argument("--package", required=True, type=int)
    local.add_argument("--order", required=True)
    model = sub.add_parser("model", help="explicit opt-in: send one synthetic ticket to a compatible API")
    model.add_argument("id")
    model.add_argument("--base-url", required=True)
    model.add_argument("--model",required=True)
    for cmd in (local,replay,model):
        cmd.add_argument("--rules",type=Path,default=BASE/"reports"/"skills.json")
    args=parser.parse_args()
    if args.command == "benchmark":
        result = await evaluate(args.data)
        args.out.mkdir(parents=True,exist_ok=True)
        write_json(args.out/"results.json",result)
        write_json(args.out/"skills.json",result["active"])
        write_json(args.out/"cases.json",result["memory"])
        write_json(args.out/"traces.otlp.json",traces(result["chosen"]))
        render(result,args.out/"index.html")
        print("AgentHarbor gate:", result["gate"])
        for name,stats in result["summary"].items():
            print(name,stats)
        full=result["exhaustive"]
        print("holdout (all probes):",sum(x["passed"] for x in full),"/",len(full),
              "tools:",sum(len(x["events"]) for x in full))
        print((args.out/"index.html").resolve())
        return
    rules = json.loads(args.rules.read_text(encoding="utf8"))
    provider = None
    if args.command == "inspect":
        ticket = LocalQuota(args.port,args.package,args.order)
    else:
        row = next((r for r in load_cases(BASE/"data") if r["id"]==args.id),None)
        if not row:
            parser.error("Unknown case ID")
        ticket = Ticket(row)
        if args.command=="model":
            provider=Compatible(args.base_url,args.model)
    result=await diagnose(ticket, rules, provider=provider)
    book=args.rules.with_name("cases.json")
    if book.is_file():
        cases=json.loads(book.read_text(encoding="utf8"))
        result["related"]=compare(ticket.observed,[row for row in cases if row["ref"] != ticket.row.get("id")])
    result.update(title=TITLES[result["cause"]],next_step=ADVICE[result["cause"]])
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=="__main__":
    asyncio.run(main())
