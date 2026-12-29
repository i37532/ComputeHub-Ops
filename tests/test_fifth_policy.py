import asyncio
import unittest
from unittest.mock import AsyncMock

from ops.audit import load
from ops.fourth import FOURTH
from ops.fifth_policy import issues, focus, reconcile, review_prompt
from ops.harness_probe import run_probes, inspect_tools
from ops.freshness import present
from ops.runtime import Ticket, encode

REF = load(FOURTH/"observations.json")
ROWS = load(FOURTH/"trials.json")


class Diagnosis(unittest.TestCase):
    def test_harness_transport_reconstruction(self):
        results = asyncio.run(run_probes())
        self.assertEqual(len(results),4)
        self.assertTrue(all(r["unaltered"] and r["status"]=="COMPLETED" for r in results))
        self.assertEqual(sum(r["verified_review_hashes"] for r in results),5)

    def test_missing_and_modified_tool_message(self):
        events = [dict(tool="order",data={"http":404})]
        with self.assertRaises(ValueError):
            inspect_tools([],events)
        calls = [dict(role="assistant",tool_calls=[{"id":"x","function":{"name":"order"}}]),
                 dict(role="tool",tool_call_id="x",name="order",content='{"http":200}')]
        with self.assertRaises(ValueError):
            inspect_tools(calls,events)

    def test_only_two_past_failures_ask_for_review(self):
        flagged = []
        for row in ROWS:
            a = row["attempts"][-1]
            obs = present({k:REF[row["ticket"]][k] for k in a["tools"]})
            if issues(a["answer"],obs):
                flagged.append((row["model"],row["ticket"]))
        self.assertEqual(flagged,[("glm-4.7-flashx","R03"),("glm-4.7-flashx","R06")])

    def test_expired_and_missing_do_not_force_a_label(self):
        for code in ["R05","R08"]:
            obs = present(REF[code])
            self.assertFalse(issues(encode({"cause":"UNKNOWN","evidence":list(obs)}),obs))

    def test_focused_review(self):
        obs = present(REF["R06"])
        text = encode({"cause":"CONFIRMED","evidence":list(obs)})
        prompt = review_prompt(text,obs,obs,2)[-1]["content"]
        self.assertNotIn("delivery",prompt)
        self.assertEqual(prompt.count("+1"),2)
        self.assertNotIn("WARMUP_DRIFT",prompt)
        self.assertNotIn("R06",prompt)

    def test_review_of_unsupported_abstention(self):
        t = Ticket(present(REF["R03"]))
        for k in ("order","stock"):
            t.registry().get(k).func()
        client = AsyncMock()
        client.final_text = encode(dict(cause="UNKNOWN",evidence=list(t.observed)))
        client.usage = [1,1]
        client.finish = "stop"
        def reply(_):
            client.usage.append(1)
            client.final_text = encode(dict(cause="UNKNOWN",evidence=list(t.observed)))
        client.reconsider.side_effect = reply
        steps = asyncio.run(reconcile(t,client,"COMPLETED"))
        self.assertEqual(len(steps),3)
        self.assertEqual(steps[-1]["errors"],["unsupported_abstention"])
        self.assertEqual(len(t.events),4)
