import copy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from demo import (BLOCK, TARGET, FEE, CHAIN, TOKEN, compare_report,
                  encoded, example, observed, recovery_request, run)
from agentguild_lookup_review import Hold


def compare(a, b, **override):
    flags = dict(target=TARGET, block_hash=BLOCK, chain=CHAIN, finalized=True)
    flags.update(override)
    return compare_report(encoded(a), encoded(b), **flags)


class Evidence(unittest.TestCase):
    def test_isolated_counts(self):
        r = run()
        self.assertEqual(r["subject"], {"compared_logs": 3, "gross_event_units": "820500",
            "orders_assigned": 0, "authorized_actions": [], "unassigned_usdc": [
                {"index": 51, "atomic": "400000"}, {"index": 52, "atomic": "400000"},
                {"index": 53, "atomic": "20500"}]})
        self.assertEqual(len(r["local_example_only"]["attempts"]), 2)

    def test_canonical_block_and_target(self):
        for key, value in (("target", FEE), ("block_hash", TARGET), ("chain", "eip155:1"),
                           ("finalized", 1), ("finalized", False)):
            self.assertRaises(Hold, compare, *example(), **{key:value})

    def test_bad_summary_and_status(self):
        for key, value in (("tx_hash", FEE), ("chain_id", False), ("chain", "polygon"), ("found", 1),
                           ("logs_truncated", True), ("status", "failed"), ("logs_count", 2),
                           ("block_number", 19), ("logs", {}), ("transfer_summary", None)):
            a, b = example()
            a[key] = value
            self.assertRaises(Hold, compare, a, b)
        for key, value in (("total_amount", "0.82"), ("total_raw", "820501"), ("token", "0x"+"1"*40),
                           ("transfer_count", True), ("symbol", "USD"), ("decimals", 8)):
            a, b = example()
            a["transfer_summary"]["by_token"][0][key] = value
            self.assertRaises(Hold, compare, a, b)

    def test_missing_and_changed_row(self):
        for i in range(3):
            a, b = example()
            a["logs"].pop(i)
            a["logs_count"] -= 1
            self.assertRaises(Hold, compare, a, b)
            for key, value in (("log_index", i), ("token", "0x"+"3"*40), ("from", "0x"+"6"*40),
                               ("to", "0x"+"7"*40), ("data", FEE), ("amount_raw", "1"),
                               ("amount", "1"), ("amount", "4e-1"), ("amount", "0.4\n"),
                               ("event", "unknown"), ("topics", [])):
                a, b = example()
                a["logs"][i][key] = value
                self.assertRaises(Hold, compare, a, b)

    def test_receipt_scope(self):
        for key, val in (("blockHash", FEE), ("blockNumber", "0x0"), ("transactionHash", FEE),
                         ("removed", True), ("logIndex", "0x01"), ("transactionIndex", True)):
            a, b = example()
            b["logs"][2][key] = val
            self.assertRaises(Hold, compare, a, b)
        a, b = example()
        b["status"] = "0x0"
        self.assertRaises(Hold, compare, a, b)

    def test_duplicates_and_gaps_even_if_both_agree(self):
        for index in (51, 54):
            a, b = example()
            b["logs"][1]["logIndex"] = hex(index)
            a["logs"][1]["log_index"] = index
            self.assertRaises(Hold, compare, a, b)
        a, b = example()
        a["transfer_summary"]["by_token"] *= 2
        self.assertRaises(Hold, compare, a, b)

    def test_no_transfer(self):
        a, b = example()
        a.update(logs=[], logs_count=0, transfer_summary={"by_token":[]})
        b["logs"] = []
        self.assertEqual(compare(a,b)["unassigned_usdc"], [])

    def test_parser_limits(self):
        a, b = example()
        for data in (b"", b" "*2000001, b"\xff", encoded(a)[:-1]+b',"status":"success"}',
                     encoded(a)[:-1]+b',"extra":Infinity}', b"[1]", b"["*5000+b"]"*5000):
            self.assertRaises(Hold, compare_report, data, encoded(b), target=TARGET,
                              block_hash=BLOCK, chain=CHAIN, finalized=True)

    def test_source_label_is_not_payment(self):
        a, b = example()
        a["arbitrary"] = "paid in full"
        self.assertEqual(compare(a, b)["orders_assigned"], 0)


class LocalMapping(unittest.TestCase):
    def test_two_fees_one_settlement_transaction(self):
        result = run()["local_example_only"]["attempts"]
        self.assertEqual(result, [dict(purchase=1, terms=i, authorization=i, transfer=i,
                                     settlement="confirmed", delivered=i==2) for i in (1,2)])

    def test_two_attempts_one_fee(self):
        a, b = observed(), observed()
        b["delivered"] = True
        values = recovery_request([a, b])["attempts"]
        self.assertEqual([x["transfer"] for x in values], [1,1])
        self.assertEqual([x["authorization"] for x in values], [1,1])

    def test_separate_purchase_reuse_visible(self):
        a, b = observed(), observed()
        b["order"] = "9"*64
        values = recovery_request([a, b])["attempts"]
        self.assertEqual([x["transfer"] for x in values], [1,1])
        self.assertEqual([x["purchase"] for x in values], [1,2])

    def test_no_charge_claim_from_lost_response(self):
        for s in ("unknown","pending","consumed","unused_after_expiry"):
            v = dict(observed(), charge=None, settlement=s)
            row, = recovery_request([v])["attempts"]
            self.assertNotIn("transfer", row)
            self.assertEqual(row["settlement"], s)

    def test_unverified_or_ambiguous(self):
        for key, val in (("log_index", False), ("log_index", -1), ("verified", 1),
                         ("asset", "USDC"), ("tx", TARGET), ("chain", "eip155:1")):
            a = observed()
            a["charge"][key] = val
            self.assertRaises(Hold, recovery_request, [a])
        for key, val in (("charge",None),("settlement","unknown"),("target","abc"),
                         ("input_hash","a"),("delivered",1),("secret","extra")):
            self.assertRaises(Hold, recovery_request, [dict(observed(), **{key:val})])

    def test_mixed_evidence(self):
        a, b = observed(), observed()
        self.assertRaises(Hold, recovery_request, [a,dict(b, input_hash="1"*64)])
        self.assertRaises(Hold, recovery_request, [a,dict(b, target="0x"+"8"*64)])

    def test_limit_and_redaction(self):
        v = [dict(observed(i),authorization=f"{i+1:064x}") for i in range(32)]
        self.assertRaises(Hold, recovery_request, [])
        self.assertRaises(Hold, recovery_request, v+[observed()])
        before = copy.deepcopy(v)
        result = recovery_request(v)
        self.assertEqual(v,before)
        self.assertEqual(result["attempts"][-1]["transfer"], 32)
        for field in (FEE,TARGET,TOKEN,v[0]["authorization"],v[0]["order"],"0x","input_hash","verified"):
            self.assertNotIn(field,json.dumps(result))


if __name__ == "__main__":
    unittest.main()
