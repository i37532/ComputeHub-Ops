import asyncio
import copy
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from ops.runtime import (Ticket, LocalQuota, Compatible, BASE, TOOLS, gate,
                         ScriptedScenarioProvider, LLMResponse)
from ops.skills import facts, propose, supports
from ops.agent import diagnose
from ops.benchmark import evaluate, load_cases, grade
from ops.history import casebook, traces

def run(coro):
    return asyncio.run(coro)


class RulesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run(evaluate())
        cls.rows = {x["id"]:x for x in load_cases(BASE/"data")}
        cls.rules = cls.r["active"]

    def test_distinct_groups_and_paired_control(self):
        self.assertTrue(self.r["gate"]["accepted"])
        self.assertTrue(self.rules)
        self.assertEqual(set(self.r["training"]), {r["task_id"] for r in self.r["chosen"] if r["split"]=="dev"})
        chosen = {x["task_id"]:x for x in self.r["chosen"] if x["split"]=="holdout"}
        self.assertEqual(8,len(chosen))
        self.assertTrue(all(x["passed"] for x in self.r["chosen"]))
        self.assertTrue(all(x["passed"] for x in self.r["exhaustive"]))
        for full in self.r["exhaustive"]:
            lean=chosen[full["task_id"]]
            self.assertEqual(lean["cause"],full["cause"])
            self.assertEqual(lean["task_hash"],full["task_hash"])
            self.assertLessEqual(len(lean["events"]),len(full["events"]))

    def test_no_holdout_in_skill_learning_or_gate(self):
        with self.assertRaises(ValueError):
            propose(self.r["chosen"])
        with self.assertRaises(ValueError):
            gate(self.r["baseline"],self.r["chosen"])

    def test_memory_is_dev_only_without_self_match(self):
        with self.assertRaises(ValueError):
            casebook(self.r["chosen"])
        for run_result in self.r["chosen"]:
            self.assertTrue(run_result["related"])
            for ref in run_result["related"]:
                self.assertIn(ref["ref"],self.r["training"])
                self.assertNotEqual(ref["ref"],run_result["task_id"])

    def test_telemetry_is_linked_and_minimal(self):
        payload=traces(self.r["chosen"])
        spans=payload["resourceSpans"][0]["scopeSpans"][0]["spans"]
        roots={s["spanId"]:s["traceId"] for s in spans if "parentSpanId" not in s}
        self.assertEqual(len(roots),len(self.r["chosen"]))
        for span in spans:
            self.assertLessEqual(int(span["startTimeUnixNano"]), int(span["endTimeUnixNano"]))
            if "parentSpanId" in span:
                self.assertEqual(roots[span["parentSpanId"]],span["traceId"])
        self.assertNotIn("orderNo",str(payload))
        self.assertNotIn("tenantId",str(payload))

    def test_gate_blocks_regression(self):
        b=[r for r in self.r["baseline"] if r["split"]!="holdout"]
        c=copy.deepcopy([r for r in self.r["chosen"] if r["split"]!="holdout"])
        old=next(r for r in b if r["split"]=="regression" and r["passed"])
        next(r for r in c if r["task_id"]==old["task_id"])["passed"]=False
        self.assertFalse(gate(b,c)["accepted"])

    def test_boundary_and_stale_data(self):
        q=dict(acked=False,pending=1,ageSec=30,sampleAgeSec=10)
        self.assertIn("recent", facts({"delivery": q}))
        q["ageSec"]=31
        self.assertIn("old", facts({"delivery": q}))
        q["sampleAgeSec"]=11
        self.assertFalse(facts({"delivery": q}))

    def test_ambiguous_does_not_replay(self):
        for key in ("C26","C29"):
            t=Ticket(self.rows[key])
            res=run(diagnose(t,self.rules))
            self.assertEqual("UNKNOWN",res["cause"])
            self.assertEqual(set(t.registry()._tools),set(TOOLS))
            self.assertTrue(all(t.registry().get(k).read_only for k in TOOLS))

    def test_false_evidence_rejected(self):
        fake=ScriptedScenarioProvider([LLMResponse('{"cause":"CONFIRMED","evidence":["order","stock"]}')])
        res=run(diagnose(Ticket(self.rows["C28"]),self.rules,provider=fake))
        self.assertFalse(res["verified"])
        self.assertEqual("UNKNOWN",res["cause"])

    def test_cross_ticket_binding(self):
        with self.assertRaises(ValueError):
            LocalQuota(8080,1002,"CH-1001-1234")
        spec=Ticket(self.rows["C28"]).registry().get("order")
        with self.assertRaises(Exception):
            spec.validate_args({"orderNo":"other"})

    def test_grader_rejects_fabricated_read(self):
        row=self.rows["C31"]
        rep=run(diagnose(Ticket(row),self.rules))
        rep["events"][0]["data"]={"not":"what tool returned"}
        truth=json.loads((BASE/"data/truth.json").read_text())["C31"]
        self.assertFalse(grade(row,truth,rep)["passed"])

    def test_missing_order_needs_two_sources(self):
        r=self.rows["C28"]
        self.assertFalse(supports("PERSIST_FAILED",r,["order","stock","delivery"]))
        self.assertTrue(supports("PERSIST_FAILED",r,["order","stock","delivery","compensation"]))

    def test_no_truth_or_split_in_observations(self):
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder)
            (p/"observations.json").write_text('[{"id":"x","expected":"CONFIRMED"}]')
            with self.assertRaises(ValueError):
                load_cases(p)

    def test_read_only_local_adapter_and_model_protocol(self):
        requests=[]
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args): pass
            def send(self,obj):
                body=json.dumps(obj).encode()
                self.send_response(200)
                self.send_header("Content-Length",str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            def do_GET(self):
                requests.append(self.path)
                if "orders/" in self.path:
                    self.send(dict(orderNo="CH-1001-AB",packageId=1001,tenantId="private",status="CONFIRMED"))
                else:
                    self.send(dict(packageId=1001,redisStock=99,dbAvailableStock=99,orderCount=1,distinctTenants=1))
            def do_POST(self):
                payload=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append(payload)
                count=sum(m["role"]=="tool" for m in payload["messages"])
                if count<2:
                    fn={"name":("order","stock")[count],"arguments":"{}"}
                    msg={"content":None, "tool_calls":[{"function":fn,"id":f"k{count}","type":"function"}]}
                else:
                    msg={"content":'{"cause":"CONFIRMED","evidence":["order","stock"]}'}
                self.send({"choices":[{"message":msg}],"usage":{"prompt_tokens":40,"completion_tokens":6}})
        srv=ThreadingHTTPServer(("127.0.0.1",0),Handler)
        worker=threading.Thread(target=srv.serve_forever,daemon=True)
        worker.start()
        try:
            port=srv.server_port
            result=run(diagnose(LocalQuota(port,1001,"CH-1001-AB"),self.rules))
            self.assertNotIn("private",str(result))
            self.assertEqual("CONFIRMED",result["cause"])
            self.assertEqual(["/api/quota/orders/CH-1001-AB","/api/quota/reconcile/1001"],requests)
            with patch.dict("os.environ",{"COMPUTEHUB_MODEL_KEY":""}):
                provider=Compatible(f"http://127.0.0.1:{port}/v1","test-loopback")
                res=run(diagnose(Ticket(self.rows["C30"]),self.rules,provider=provider))
            self.assertTrue(res["verified"])
            self.assertEqual(138,res["tokens"])
            self.assertEqual(5,len(requests))
            self.assertNotIn("workspace sandbox",str(requests).lower())
        finally:
            srv.shutdown()
            srv.server_close()
            worker.join()
