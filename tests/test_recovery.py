"""Offline tests: use only saved observations and synthetic completion stubs."""
import asyncio
from copy import deepcopy
import unittest
from unittest.mock import AsyncMock

from ops.audit import load
from ops.feedback import complete, messages, problems, reconcile
from ops.recover import THIRD
from ops.runtime import Ticket, encode
from ops.three_rounds import check_row, verify_three

REF = load(THIRD/"observations.json")
ROWS = load(THIRD/"trials.json")


def bind(code, names):
    ticket = Ticket(REF[code])
    for name in names:
        ticket.registry().get(name).func()
    return ticket


class FeedbackTests(unittest.TestCase):
    def test_three_way_replay(self):
        report = verify_three()
        self.assertTrue(report["same_observations"])
        self.assertEqual([report[k]["passed"] for k in ("round1","round2","round3_initial","round3")],
                         [0,3,3,7])
        self.assertEqual(report["fixed_within_round3"], ["R02","R05","R06","R07"])
        self.assertFalse(report["regressed_vs_round2"])
        self.assertEqual(report["reviews"],7)

    def test_minimal_repair_reads(self):
        for code,extra in [("R01",[]),("R06",["warmup"]),("R07",["delivery","compensation"]),
                           ("R08",["delivery","compensation"])]:
            t = bind(code,["order","stock"])
            self.assertEqual(complete(t),extra)
            self.assertEqual(complete(t),[])
            self.assertEqual(len(t.events),2+len(extra))

    def test_unavailable_is_not_requeried(self):
        t = bind("R05",[])
        complete(t)
        self.assertEqual(complete(t),[])
        self.assertTrue(t.observed["delivery"]["unavailable"])
        self.assertEqual(len(t.events),4)

    def test_confirmed_but_high_cache_prioritizes_warmup_not_ack(self):
        text = ROWS[5]["attempts"][0]["answer"]
        self.assertEqual(problems(text,REF["R06"],archived=True),["ack"])
        self.assertEqual(problems(text,REF["R06"]),["warmup"])
        self.assertEqual(problems(ROWS[1]["attempts"][0]["answer"],REF["R02"]),["ack"])

    def test_replay_all_initial_answers_after_priority_fix(self):
        changed = []
        for row in ROWS:
            a = row["attempts"][0]
            obs = {k:REF[row["ticket"]][k] for k in a["tools"]}
            new = problems(a["answer"],obs)
            self.assertEqual(bool(new),bool(a["errors"]))
            if new != a["errors"]:
                changed.append(row["ticket"])
        self.assertEqual(changed,["R06"])

    def test_rejected_input_cannot_inject_new_instructions(self):
        t = bind("R07",["order","stock"])
        before = dict(t.observed)
        complete(t)
        prompt = encode(messages("arbitrary_untrusted_text", before,t.observed,1))
        for blocked in ["R07","arbitrary_untrusted_text","expected","ticket","packageId","tenantId"]:
            self.assertNotIn(blocked,prompt)
        self.assertIn("ageSec",prompt)

    def test_preserve_success_no_model_retry(self):
        row = ROWS[0]["attempts"][0]
        client = AsyncMock()
        client.final_text,client.usage = row["answer"],[1,2]
        t = bind("R01",row["tools"])
        history = asyncio.run(reconcile(t,client,"COMPLETED"))
        self.assertEqual(len(history),1)
        client.reconsider.assert_not_awaited()

    def test_retry_ceiling_and_stale_evidence(self):
        initial = ROWS[-1]["attempts"][0]
        for count,allowed in [(1,2),(6,1),(7,0)]:
            client = AsyncMock()
            client.final_text = initial["answer"]
            client.finish = "stop"
            client.usage = [1]*count
            client.reconsider.side_effect = lambda msg: client.usage.append(1)
            ticket = bind("R08",initial["tools"])
            steps = asyncio.run(reconcile(ticket,client,"COMPLETED"))
            self.assertEqual(client.reconsider.await_count,allowed)
            self.assertIn("stale",steps[-1]["errors"])
            self.assertEqual(len(ticket.events),len(initial["tools"]))

    def test_no_retry_on_incomplete_initial_session(self):
        t = bind("R03",[])
        client = AsyncMock()
        client.final_text,client.usage = "",[1]
        asyncio.run(reconcile(t,client,"INCOMPLETE"))
        client.reconsider.assert_not_awaited()

    def test_edited_feedback_detected(self):
        r = deepcopy(ROWS[1])
        r["attempts"][-1]["feedback_sha256"] = "0"*64
        with self.assertRaisesRegex(ValueError,"Review message mismatch"):
            check_row(r,REF)

    def test_no_reuse_when_evidence_changes(self):
        obs = REF["R08"]
        changed = dict(obs,delivery=REF["R03"]["delivery"])
        with self.assertRaises(ValueError):
            messages(ROWS[-1]["attempts"][0]["answer"],obs,changed,1)
