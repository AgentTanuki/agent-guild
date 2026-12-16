from copy import deepcopy
from pathlib import Path
import json
import subprocess
import sys
import unittest
from example import ag, fictional, number, abi


class Review(unittest.TestCase):
    def setUp(self):
        self.d = fictional()
        self.pin = ag.digest(self.d["scope"])

    def read(self, doc=None, pin=None, observed=False):
        if doc is None:
            doc = self.d
        result = ag.review(doc if isinstance(doc, bytes) else ag.canon(doc),
                           self.pin if pin is None else pin)
        self.assertEqual(result["decision"], "hold")
        self.assertEqual(result["authorized_actions"], [])
        self.assertIs(result["settlement_confirmed"], False)
        self.assertIs(result["authorizes_payment"], False)
        self.assertEqual(result["outcome"], "selection_observed" if observed else "unresolved")
        if not observed:
            self.assertNotIn("selection", result)
        return result

    def change(self, doc, fn):
        for r in doc["views"]:
            fn(r)
        return doc

    def test_jury(self):
        r = self.read(observed=True)
        self.assertEqual(r["selection"]["submission_id"], 2)
        self.assertEqual(r["selection"]["route"], "jury")
        self.assertEqual(r["listing"]["flagged"], [1, 2])
        self.assertEqual(r["listing"]["missing_ids"], [0])
        self.assertFalse(r["listing"]["positive_flags_match_selection"])
        self.assertEqual(r["listing"]["final_times_across_cutoff"], [2])
        self.assertEqual(r["listing"]["difference_seconds"], 8)

    def test_creator(self):
        r = self.read(fictional(True), observed=True)
        self.assertEqual(r["selection"]["route"], "creator")

    def test_board_order(self):
        d = self.d
        a = self.read(d, observed=True)
        d["board"]["submissions"].reverse()
        self.assertEqual(a, self.read(d, observed=True))

    def test_missing_selected(self):
        self.d["board"].update(submissions=[], submissionCount=0)
        r = self.read(observed=True)
        self.assertEqual(r["listing"]["missing_ids"], [0, 1, 2])
        self.assertFalse(r["listing"]["positive_flags_match_selection"])
        self.assertEqual(r["selection"]["submission_id"], 2)

    def test_flags(self):
        d = self.d["board"]["submissions"]
        d[0]["paidWinner"] = None
        a = self.read(observed=True)
        self.assertEqual(a["listing"]["unknown_flags"], [1])
        d[0]["paidWinner"] = 1
        self.read()

    def test_id_collision(self):
        self.d["board"]["submissions"][0]["submissionId"] = 2
        self.read()

    def test_different_claimed_winner(self):
        self.d["board"]["winner"] = "0x"+"aa"*20
        self.read()

    def test_cutoff(self):
        for t in range(98, 111):
            self.d["scope"]["before_utc"] = t
            pin = ag.digest(self.d["scope"])
            r = self.read(pin=pin, observed=True)
            self.assertEqual(r["selection"]["before_cutoff"], 100 < t)
            self.assertEqual(r["listing"]["board_before_cutoff"], 108 < t)
            self.assertEqual(r["listing"]["final_times_across_cutoff"], [2] if 100 < t <= 108 else [])

    def test_scoped(self):
        for key, replacement in (("amount_wei", "61"), ("before_utc", 106), ("job", 74),
                                 ("winner", "0x"+"aa"*20), ("tx", "0x"+"01"*32)):
            d = deepcopy(self.d)
            d["scope"][key] = replacement
            self.assertEqual(self.read(d)["reason"], "scope_changed")
        self.read(pin="0"*64)

    def test_readers(self):
        self.d["views"][0]["reader"] = "two"
        self.read()
        self.d["views"].pop()
        self.read()

    def test_mismatch(self):
        d = self.d["views"][0]["receipt"]
        d["transactionIndex"] = "0x4"
        for row in d["logs"]:
            row["transactionIndex"] = "0x4"
        self.assertEqual(self.read()["reason"], "reader_disagreement")

    def test_one_copy_changed(self):
        for name, key in [("block", "timestamp"), ("snapshot", "hash"),
                          ("receipt", "transactionHash"), ("bounty", "result"),
                          ("submissions", "params")]:
            d = deepcopy(self.d)
            d["views"][1][name][key] = None
            self.read(d)

    def test_shared_wrong_reference(self):
        for key, value in (("blockNumber", "0x1"), ("blockHash", "0x"+"00"*32),
                           ("transactionIndex", "0x2"), ("removed", True),
                           ("transactionHash", "0x"+"ff"*32), ("logIndex", "0x8")):
            self.read(self.change(deepcopy(self.d), lambda x: x["receipt"]["logs"][1].update({key:value})))

    def test_wrong_value(self):
        self.read(self.change(self.d, lambda v: v["receipt"]["logs"][1].update(data=number(61))))

    def test_false_approval(self):
        def fail(v):
            v["receipt"]["logs"][0]["data"] = abi(
                ["bool","bool","uint256","uint256","string"], [True,False,90,10,"example"])
        self.read(self.change(self.d, fail))

    def test_unrelated_creator(self):
        def swap(v):
            v["receipt"]["logs"][0]["topics"][3] = number(0)
        self.read(self.change(fictional(True), swap))

    def test_wrong_submission(self):
        def other(v):
            v["receipt"]["logs"][0]["topics"][2] = number(1)
        self.read(self.change(self.d, other))

    def test_deferred(self):
        def insert(v):
            logs = v["receipt"]["logs"]
            logs.append(dict(logs[-1], topics=[ag.DEFER, logs[-1]["topics"][2]], logIndex="0xa"))
            v["receipt"]["logsBloom"] = ag.logs_bloom(logs)
        self.assertEqual(self.read(self.change(self.d, insert))["reason"], "deferred_credit_possible")
        self.change(self.d, lambda v: v["receipt"]["logs"].pop())
        self.assertEqual(self.read()["reason"], "inconsistent_receipt_filter")

    def test_receipt_reverted(self):
        self.read(self.change(self.d, lambda v: v["receipt"].update(status="0x0")))

    def test_filter_does_not_see_a_changed_amount(self):
        def adjust(v):
            receipt = v["receipt"]
            receipt["logs"][1]["data"] = number(59)
            self.assertEqual(receipt["logsBloom"], ag.logs_bloom(receipt["logs"]))
        self.assertEqual(self.read(self.change(self.d, adjust))["reason"], "amount")

    def test_filter_does_not_see_swapped_events(self):
        def swap(v):
            receipt = v["receipt"]
            receipt["logs"].reverse()
            self.assertEqual(receipt["logsBloom"], ag.logs_bloom(receipt["logs"]))
        self.assertEqual(self.read(self.change(self.d, swap))["reason"], "log_order")

    def test_duplicate_events_share_the_filter(self):
        def extra(v):
            receipt = v["receipt"]
            receipt["logs"].append(dict(receipt["logs"][1], logIndex="0xa"))
            self.assertEqual(receipt["logsBloom"], ag.logs_bloom(receipt["logs"]))
        self.assertEqual(self.read(self.change(self.d, extra))["reason"], "unsupported_sequence")

    def test_same_bad_selection_even_after_recomputing_filter(self):
        def swap(v):
            receipt = v["receipt"]
            receipt["logs"][0]["topics"][2] = number(1)
            receipt["logsBloom"] = ag.logs_bloom(receipt["logs"])
        self.assertEqual(self.read(self.change(self.d, swap))["reason"], "selected_status")

    def test_missing_one_duplicate_can_be_invisible(self):
        # Two readers can omit a log and still supply a matching receipt filter.
        # If the remaining logs are consistent, checking a local copy cannot prove completeness.
        for v in self.d["views"]:
            receipt = v["receipt"]
            plus_one = receipt["logs"] + [dict(receipt["logs"][1], logIndex="0xa")]
            self.assertEqual(receipt["logsBloom"], ag.logs_bloom(plus_one))
        self.read(observed=True)

    def test_ambiguous_input(self):
        for item in [b'{"board":0,"board":1}', b"x"*(ag.MAX_BYTES+1), b"\xff", b"\x00",
                     b"NaN", b"0.1", b"["*5000, b"{}"]:
            self.read(item)

    def test_array_count(self):
        data = number(32) + number(2**255)[2:]
        self.assertEqual(self.read(self.change(self.d, lambda v:
            v["submissions"].update(result=data)))["reason"], "row_limit")

    def test_cli(self):
        for pin, rc in [(self.pin, 0), ("0"*64, 2)]:
            r = subprocess.run([sys.executable, "-B", str(Path(__file__).with_name("read.py")), pin],
                               input=ag.canon(self.d), capture_output=True, timeout=20)
            self.assertEqual(r.returncode, rc, r.stderr)
            self.assertEqual(json.loads(r.stdout)["authorized_actions"], [])


class FullResponses(unittest.TestCase):
    def setUp(self):
        self.d = fictional()
        self.pin = ag.digest(self.d["scope"])
        self.expected = ag.review(ag.canon(self.d), self.pin)
        job = self.d["board"]
        job.update(onChain=True, bountyAmount=0.25, description="untrusted text")
        self.d["board"] = dict(success=True, job=job)
        for view in self.d["views"]:
            view["block"]["other"] = 3
            view["receipt"]["unrelated"] = None
            for log in view["receipt"]["logs"]:
                log.update(blockTimestamp="0x64", blockTimestampMs=hex(100200))

    def result(self):
        return ag.review(ag.canon(self.d), self.pin, saved=True)

    def test_saved_equivalent(self):
        self.assertEqual(self.result(), self.expected)
        self.assertNotIn("untrusted text", str(self.result()))

    def test_saved_cli(self):
        result = subprocess.run([sys.executable, "-B", str(Path(__file__).with_name("read.py")),
                                 "--saved", self.pin], input=ag.canon(self.d), capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), self.expected)

    def test_wrong_timestamp(self):
        self.d["views"][1]["receipt"]["logs"][0]["blockTimestampMs"] = hex(101000)
        self.assertEqual(self.result()["reason"], "log_timestamp")

    def test_unsynced_board(self):
        self.d["board"]["job"]["onChain"] = False
        self.assertEqual(self.result()["reason"], "board_not_linked")

    def test_inexact_time(self):
        self.d["board"]["job"]["settledAt"] = 108.0
        self.assertEqual(self.result()["outcome"], "unresolved")

    def test_omitted_flag(self):
        del self.d["board"]["job"]["submissions"][0]["paidWinner"]
        self.assertEqual(self.result()["listing"]["unknown_flags"], [1])

    def test_duplicate_id(self):
        raw = ag.canon(self.d).replace(b'"submissionId":1', b'"submissionId":8,"submissionId":1')
        self.assertEqual(ag.review(raw, self.pin, saved=True)["reason"], "duplicate_key")

    def test_changed_amount_at_source(self):
        self.d["views"][0]["receipt"]["logs"][1]["data"] = number(61)
        self.assertEqual(self.result()["reason"], "amount")

    def test_registry_label_not_proof(self):
        self.d["board"]["success"] = 1
        self.assertEqual(self.result()["outcome"], "unresolved")
