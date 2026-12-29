"""Checks for live results and guardrails. These tests never open a connection."""
import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ops.audit import BASE, ENDPOINTS, check, load, validate, verify
from ops.live import BridgeTicket, OfficialClient
from ops.runtime import TOOLS
from ops.skills import supports


class PairedResults(unittest.TestCase):
    def setUp(self):
        self.path = BASE / "reports" / "live"
        self.obs = load(self.path / "observations.json")
        self.rows = load(self.path / "trials.json")
        self.attempts = {m:v["attempts"] for m,v in load(self.path / "summary.json").items()}

    def test_reproduce_counts(self):
        result = verify(self.path)
        self.assertEqual(set(result), set(ENDPOINTS))
        self.assertEqual(len(self.rows), 16)
        self.assertTrue(all(item["trials"] == 8 for item in result.values()))

    def test_no_replacing_a_failure_with_a_repeat(self):
        self.rows[-1] = self.rows[0]
        with self.assertRaises(ValueError):
            validate(self.rows, self.obs, self.attempts)

    def test_no_private_metadata(self):
        self.obs["R01"]["stock"]["orderNo"] = "should never be exported"
        with self.assertRaises(ValueError):
            validate(self.rows, self.obs, self.attempts)

    def test_order_404_and_stock_gap_do_not_identify_cause(self):
        self.assertEqual(self.obs["R02"]["order"], self.obs["R03"]["order"])
        self.assertEqual(self.obs["R02"]["stock"], self.obs["R03"]["stock"])
        self.assertTrue(self.obs["R02"]["delivery"]["acked"])
        self.assertFalse(self.obs["R03"]["delivery"]["acked"])
        self.assertTrue(self.obs["R02"]["compensation"]["pendingForOrder"])
        self.assertFalse(self.obs["R03"]["compensation"]["pendingForOrder"])

    def test_unknown_requires_evidence_and_freshness_check(self):
        for code in ("R05","R08"):
            events = [{"tool":k,"data":self.obs[code][k]} for k in ("order","stock","delivery","compensation")]
            run = dict(status="COMPLETED",verified=True,cause="UNKNOWN",events=events,evidence=["order","stock"])
            self.assertEqual(check(code,run,self.obs), "incomplete_evidence")
            run["evidence"].extend(["delivery","compensation"])
            self.assertEqual(check(code,run,self.obs), "ok")
            events[0]["data"] = {"http":200}
            self.assertEqual(check(code,run,self.obs), "state_changed")

    def test_equal_wait_category_but_different_sample_age(self):
        names = ["order","stock","delivery","compensation"]
        for code, allowed in [("R03",True),("R08",False)]:
            row = self.obs[code]
            self.assertGreater(row["delivery"]["ageSec"], 30)
            self.assertEqual(supports("DELIVERY_DELAY",row,names), allowed)
        self.assertTrue(supports("UNKNOWN",self.obs["R08"],names))

    def test_edited_response_fails_proof_check(self):
        trial = next(r for r in self.rows if r["ticket"] == "R02" and r["verdict"] == "ok")
        trial["citations"] = ["order","stock"]
        with self.assertRaises(ValueError):
            validate(self.rows, self.obs, self.attempts)


class LabGuards(unittest.TestCase):
    def test_scope(self):
        with self.assertRaises(ValueError):
            BridgeTicket("other")
        with self.assertRaises(ValueError):
            BridgeTicket("R01").fetch("other")

    def test_request_budget_stops_before_network(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            (p / "calls.txt").write_text("entry\n"*112)
            provider = OfficialClient(next(iter(ENDPOINTS)), "", p)
            tools = [{"function":{"name":name}} for name in TOOLS]
            with patch.object(provider,"request") as net:
                with self.assertRaisesRegex(RuntimeError,"Request cap"):
                    asyncio.run(provider.generate([{"content":provider.response_contract}], tools))
                net.assert_not_called()


if __name__ == "__main__":
    unittest.main()
