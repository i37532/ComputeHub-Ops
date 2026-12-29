"""Offline case memory. Only adjudicated development examples are indexed."""
from .skills import facts

def casebook(examples):
    if any(r["split"]!="dev" for r in examples):
        raise ValueError("Training memory must contain only dev examples")
    return [{"ref":r["task_id"],"cause":r["expected"],
             "features":sorted(facts(r["observed"]))} for r in examples]


def compare(observed,book,limit=2):
    """Show a matching incident and a near miss of another class, after the diagnosis.
    Never let examples fill missing facts for the current order."""
    query = facts(observed)
    if not query:
        return []
    candidates=[]
    for incident in book:
        attrs=set(incident["features"])
        overlap=query & attrs
        if not overlap:
            continue
        candidates.append(dict(ref=incident["ref"],cause=incident["cause"],
                               intersection=sorted(overlap),other_only=sorted(attrs-query),
                               query_only=sorted(query-attrs),
                               score=round(len(overlap)/len(query|attrs),3)))
    chosen=[]
    for item in sorted(candidates,key=lambda x: (-x["score"],x["ref"])):
        if len(chosen)>=limit:
            break
        if all(r["cause"]!=item["cause"] for r in chosen):
            chosen.append(item)
    return chosen


def traces(rows):
    """OTLP/JSON trace payload, local only. No prompts, order IDs or tenant fields."""
    from uuid import uuid4
    spans = []
    for r in rows:
        trace_id=uuid4().hex
        root=uuid4().hex[:16]
        events=r["events"]
        if not events:
            continue
        def span(name,sid,t0,t1,attrs):
            return {"name":name,"traceId":trace_id,"spanId":sid,"kind":1,
                    "startTimeUnixNano":str(t0),"endTimeUnixNano":str(t1),
                    "attributes":[{"key":k,"value":{"stringValue":str(v)}} for k,v in attrs.items()]}
        first=min(e["unix_ns"] for e in events)
        last=max(e["unix_ns"]+e["duration_us"]*1000 for e in events)
        spans.append(span("quota.evidence",root,first,last,
                          {"ticket.ref":r["task_id"],"decision":r["cause"],"split":r["split"]}))
        for event in events:
            stamp=event["unix_ns"]
            s=span("tool."+event["tool"],uuid4().hex[:16],stamp,stamp+event["duration_us"]*1000,
                   {"seq":event["n"],"unavailable":bool(event["data"].get("unavailable"))})
            s["parentSpanId"]=root
            spans.append(s)
    return {"resourceSpans":[{"resource":{"attributes":[{"key":"service.name",
            "value":{"stringValue":"computehub-ops-replay"}}]},"scopeSpans":[
            {"scope":{"name":"ops.ticket"},"spans":spans}]}]}
