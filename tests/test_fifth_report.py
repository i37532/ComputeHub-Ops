"""Auditing requires no live model, Docker or credentials."""
from collections import Counter
from copy import deepcopy
import unittest
from xml.etree import ElementTree

from ops.audit import load
from ops.fifth import CODES, FIFTH, HOLDOUT, ORDER, check_locks
from ops.five_rounds import compare, labels, verify_five


class PublishedRun(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows=load(FIFTH/"trials.json")
        cls.ref=load(FIFTH/"observations.json")
        cls.summary=load(FIFTH/"summary.json")
        cls.counts={m:r["attempts"] for m,r in cls.summary["models"].items()}

    def test_frozen_policy_and_answer_keys(self):
        check_locks()
        expected = labels()
        self.assertEqual(Counter(expected[c] for c in HOLDOUT),
                         {v:2 for v in set(expected.values())})
        self.assertEqual(set(ORDER),set(CODES))
        self.assertEqual(len(ORDER),20)

    def test_complete_results(self):
        result=verify_five()
        self.assertEqual(len(self.rows),40)
        self.assertEqual(result,self.summary)
        for model in result["models"].values():
            for split,total in [("regression",8),("holdout",12)]:
                stats=model["round5"][split]
                self.assertEqual(stats["tickets"],total)
                self.assertEqual(stats["passed"]+len(stats["failures"]),total)
                self.assertEqual(stats["responses"],stats["harness_requests"]+stats["reviews"])
        self.assertEqual(ElementTree.parse(FIFTH/"matrix.svg").getroot().tag,"{http://www.w3.org/2000/svg}svg")

    def test_omitted_case(self):
        with self.assertRaisesRegex(ValueError,"Missing or repeated"):
            compare(self.rows[:-1],self.ref,self.counts)

    def test_changed_tool_history(self):
        changed=deepcopy(self.rows)
        changed[0]["forwarded"][0]["values"]="0"*64
        with self.assertRaisesRegex(ValueError,"Tool values mismatch"):
            compare(changed,self.ref,self.counts)

    def test_altered_evidence_fails(self):
        changed=deepcopy(self.ref)
        changed["H01"]["stock"]["redisStock"]+=1
        with self.assertRaisesRegex(ValueError,"Real stock differs"):
            compare(self.rows,changed,self.counts)

    def test_separate_answer_key(self):
        for row in self.rows:
            self.assertFalse({"expected","grade","passed","verdict"} & set(row))
            self.assertTrue(all("grade" not in a for a in row["attempts"]))

    def test_withheld_format_failure_never_passes(self):
        _,graded,_=compare(self.rows,self.ref,self.counts)
        for row,item in zip(self.rows,graded):
            if row["attempts"][0]["answer"] is None:
                self.assertIn("format",row["attempts"][0]["errors"])
                self.assertEqual(item["grades"][0]["error"],"format_text_not_retained")
                self.assertEqual(item["grades"][0]["verdict"],"invalid_or_unsupported")
            self.assertIsNotNone(row["attempts"][-1]["answer"])

    def test_missing_final_is_rejected(self):
        rows=deepcopy(self.rows)
        rows[0]["attempts"][-1]["answer"]=None
        with self.assertRaisesRegex(ValueError,"Unverifiable missing answer"):
            compare(rows,self.ref,self.counts)

    def test_review_tampering_fails(self):
        rows=deepcopy(self.rows)
        reviewed=next(r for r in rows if len(r["attempts"])>1)
        reviewed["attempts"][1]["feedback_sha256"]="0"*64
        with self.assertRaisesRegex(ValueError,"Prompt mismatch"):
            compare(rows,self.ref,self.counts)
