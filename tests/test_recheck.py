"""Offline regression suite. No provider, Docker or secret required."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ops.answers import CONTRACT, parse_answer
from ops.audit import load
from ops.compare import REPORT, review, verify_review
from ops.recheck import GLMReview, MODEL, safe_answer, score
from ops.agent import diagnose
from ops.live import RULES
from ops.runtime import Ticket, TITLES, TOOLS

VALID = '{"cause":"CONFIRMED","evidence":["order","stock"]}'
FENCE = chr(96) * 3
WRAPPED = FENCE + "json\r\n" + VALID + "\r\n" + FENCE


class ParsingTests(unittest.TestCase):
    def test_one_fence_only(self):
        self.assertEqual("invalid_json",parse_answer(WRAPPED,legacy=True).error)
        self.assertEqual("fenced_json",parse_answer(WRAPPED).encoding)
        self.assertEqual(parse_answer(VALID).cause,parse_answer(WRAPPED).cause)
        for bad in ["check\n"+WRAPPED, WRAPPED+"\nend", WRAPPED+WRAPPED, VALID+VALID,
                    VALID[:-1]+',"cause":"UNKNOWN"}', WRAPPED.replace("json","python")]:
            self.assertIsNotNone(parse_answer(bad).error)

    def test_no_free_text_or_silent_unknown(self):
        descriptive = WRAPPED.replace("CONFIRMED","订单已经确认")
        self.assertEqual(parse_answer(descriptive,legacy=True).error, "invalid_json")
        self.assertEqual(parse_answer(descriptive).error,"unknown_cause")
        self.assertIsNone(parse_answer(descriptive).cause)
        self.assertIsNone(safe_answer(descriptive))
        for text in ["", "null", "[]", "{}", VALID.replace('"CONFIRMED"', "[]"),
                     VALID.replace('["order","stock"]','"stock"'),
                     VALID.replace("stock","unauthorized")]:
            self.assertIsNotNone(parse_answer(text).error)

    def test_provider_receives_tools_and_response_contract(self):
        ref = load(REPORT/"observations.json")
        sent = []
        def respond(body):
            sent.append(body)
            calls = [dict(id=str(i),type="function",function=dict(name=k,arguments="{}"))
                     for i,k in enumerate(["order","stock"])]
            msg = {"tool_calls":calls} if len(sent)==1 else {"content":WRAPPED}
            return {"model":MODEL,"choices":[{"message":msg,"finish_reason":"stop"}],
                    "usage":{"prompt_tokens":1,"completion_tokens":1}}
        with tempfile.TemporaryDirectory() as d, patch.object(GLMReview,"request",side_effect=respond):
            cli = GLMReview(MODEL,"",Path(d))
            result = asyncio.run(diagnose(Ticket(ref["R01"]),RULES,provider=cli))
        self.assertTrue(result["verified"])
        self.assertEqual(cli.raw_cause, result["cause"])
        self.assertEqual(cli.final_format, "fenced_json")
        system = sent[0]["messages"][0]["content"]
        self.assertIn(CONTRACT,system)
        self.assertTrue(all(name in CONTRACT for name in TITLES))
        self.assertNotIn("R01",system)
        self.assertEqual(set(TOOLS), {t["function"]["name"] for t in sent[0]["tools"]})
        tool_data = {m["name"]:json.loads(m["content"]) for m in sent[1]["messages"] if m["role"]=="tool"}
        self.assertEqual(tool_data,{k:ref["R01"][k] for k in ("order","stock")})

    def test_missing_contract_blocks_the_request(self):
        with tempfile.TemporaryDirectory() as d, patch.object(GLMReview,"request") as request:
            cli = GLMReview(MODEL,"",Path(d))
            with self.assertRaisesRegex(ValueError,"contract"):
                asyncio.run(cli.generate([{"content":""}],[]))
            request.assert_not_called()


class ReviewTests(unittest.TestCase):
    def test_recompute_paired_verdicts(self):
        data = verify_review()
        self.assertTrue(data["same_observations"])
        self.assertEqual(data["before"]["valid_cause"],0)
        self.assertEqual(data["after"]["valid_cause"],8)
        self.assertEqual(data["after"]["passed"],3)
        self.assertEqual(data["after_with_old_parser"]["passed"],3)

    def test_no_credit_for_invented_evidence(self):
        ref = load(REPORT/"observations.json")
        text = VALID.replace("CONFIRMED","PERSIST_FAILED").replace('"stock"','"stock","delivery","compensation"')
        self.assertEqual(score(text,"R02",["order","stock"],"COMPLETED",ref,legacy=False)["verdict"],
                         "invalid_or_unsupported")
        self.assertEqual(score(text,"R02",list(TOOLS),"COMPLETED",ref,legacy=False)["verdict"],"ok")

    def test_edited_trial_is_detected(self):
        rows = load(REPORT/"trials.json")
        ref = load(REPORT/"observations.json")
        rows[1]["new_parser"]["verdict"] = "ok"
        with self.assertRaisesRegex(ValueError,"Verdict"):
            review(rows,ref,18)
