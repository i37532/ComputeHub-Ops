"""Offline freshness checks, including the exact messages sent to a stub transport."""
import asyncio
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ops import feedback, freshness
from ops.audit import load
from ops.fourth import (BridgeTicket, ENDPOINTS, PairedClient, RULES, THIRD, WindowTicket,
                        diagnose, record)
from ops.recover import digest
from ops.runtime import encode
from ops.skills import supports
from ops.four_rounds import FOURTH, explain, verify_four, compare

RAW = load(THIRD/"observations.json")
OLD = load(THIRD/"trials.json")


class FreshnessTests(unittest.TestCase):
    def test_boundary_independent_of_queue_time(self):
        for age in [0,30,31,5000]:
            q = dict(acked=False,pending=1,sampleAgeSec=10,ageSec=age)
            self.assertEqual(freshness.visible("delivery",q),q)
            stale = dict(q,sampleAgeSec=11)
            self.assertEqual(freshness.visible("delivery",stale),
                             {"unavailable":True,"reason":"expired"})
            self.assertEqual(stale["ageSec"],age)

    def test_bad_time_and_missing_record(self):
        for age in [-1,False,None,"31",2.5]:
            filtered = freshness.visible("delivery",dict(acked=True,ageSec=50,sampleAgeSec=age))
            self.assertEqual(filtered,{"unavailable":True,"reason":"invalid_timestamp"})
        self.assertEqual(freshness.visible("delivery",{"unavailable":True,"acked":True}),
                         {"unavailable":True})
        self.assertEqual(freshness.visible("delivery",{"pending":1})["reason"],"invalid_timestamp")

    def test_only_expired_observation_changes(self):
        ref = deepcopy(RAW)
        changed = [(code,name) for code,obs in ref.items()
                   for name,data in freshness.present(obs).items() if obs[name]!=data]
        self.assertEqual(changed,[("R08","delivery")])
        self.assertEqual(ref,RAW)
        self.assertTrue(supports("DELIVERY_DELAY",RAW["R03"],list(RAW["R03"])))
        self.assertFalse(supports("DELIVERY_DELAY",RAW["R08"],list(RAW["R08"])))

    def test_old_review_echoed_context_twice(self):
        history = OLD[-1]["attempts"]
        for i in (1,2):
            obs = {k:RAW["R08"][k] for k in history[i-1]["tools"]}
            prompt = feedback.messages(history[i-1]["answer"],obs,obs,i,archived=True)
            self.assertEqual(digest(prompt),history[i]["feedback_sha256"])
            self.assertIn("DELIVERY_DELAY",prompt[1]["content"])
            self.assertIn('"ageSec":31',prompt[1]["content"])
            self.assertIn("消息等待 31 秒",prompt[1]["content"])

    def test_model_sees_no_stale_values_on_any_attempt(self):
        async def exercise(model, folder):
            client = PairedClient(model,"",folder)
            ticket = WindowTicket("R08")
            sent = []
            def stub(body):
                sent.append(body)
                if len(sent)==1:
                    msg = {"tool_calls":[{"id":k,"function":{"name":k,"arguments":"{}"}} for k in RAW["R08"]]}
                else:
                    msg = {"content":encode({"cause":"DELIVERY_DELAY","evidence":list(RAW["R08"])})}
                return {"model":model,"choices":[{"message":msg,"finish_reason":"stop"}],
                        "usage":{"prompt_tokens":1,"completion_tokens":1}}
            with patch.object(BridgeTicket,"fetch",lambda self,k: RAW["R08"][k]),patch.object(client,"request",side_effect=stub):
                run = await diagnose(ticket,RULES,provider=client)
                history = await feedback.reconcile(ticket,client,run["status"])
            self.assertEqual(len(sent),4)
            self.assertEqual(len(history),3)
            for body in sent[1:]:
                for m in body["messages"]:
                    s = m.get("content") or ""
                    for fragment in ["R08","消息等待 31 秒",'"ageSec":31','"acked":false',
                                     '"sampleAgeSec":31','"pending":1',"前次提交的诊断代码"]:
                        self.assertNotIn(fragment,s)
                self.assertIn("expired",encode(body["messages"]))
            self.assertEqual(ticket.observed["delivery"],{"unavailable":True,"reason":"expired"})
            result = record(ticket,client,history,RAW,1.0)
            self.assertTrue(all(x["grade"]["verdict"]!="ok" for x in result["attempts"]))
            self.assertEqual(result["attempts"][-1]["grade"]["cause"],"DELIVERY_DELAY")
            self.assertNotIn("UNKNOWN",result["attempts"][-1]["answer"])

        for model in ENDPOINTS:
            with TemporaryDirectory() as d:
                asyncio.run(exercise(model,Path(d)))


class FourRoundAudit(unittest.TestCase):
    def test_coverage_and_reproducibility(self):
        data = verify_four()
        self.assertTrue(data["same_raw_observations"])
        self.assertEqual(data["changed_fields"], {"R08":["delivery"]})
        self.assertIsNone(data["models"]["deepseek-flash"]["round2"])
        self.assertIsNone(data["models"]["deepseek-flash"]["round3"])
        for model in data["models"].values():
            stats = model["round4"]
            self.assertEqual(stats["passed"]+len(stats["failures"]),8)
            self.assertGreaterEqual(stats["attempts"],stats["responses"])

    def test_trace_has_views_from_the_actual_round(self):
        trace = explain("R08")["traces"]
        self.assertEqual([e["round"] for e in trace],[3,4,4])
        self.assertEqual(trace[0]["steps"][-1]["delivery_seen"]["ageSec"],31)
        for e in trace[1:]:
            self.assertEqual(e["steps"][-1]["delivery_seen"],{"unavailable":True,"reason":"expired"})
            for step in e["steps"]:
                self.assertNotIn("消息等待 31 秒",step.get("review_context",""))

    def test_changed_model_or_score_is_rejected(self):
        rows = load(FOURTH/"trials.json")
        ref = load(FOURTH/"observations.json")
        counts = {k:v["round4"]["attempts"] for k,v in load(FOURTH/"summary.json")["models"].items()}
        changed = deepcopy(rows)
        changed[-1]["model"] = changed[-2]["model"]
        with self.assertRaisesRegex(ValueError,"ticket/model"):
            compare(changed,ref,counts)
        rows[-1]["attempts"][-1]["grade"]["cause"] = "edited"
        with self.assertRaisesRegex(ValueError,"Score mismatch"):
            compare(rows,ref,counts)
