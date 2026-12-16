"""Synthetic escrow events. No RPC, identity, payment, or contract interaction."""
from copy import deepcopy
from dataclasses import replace
from hashlib import sha3_256
import json
import unittest

from eth_hash.auto import keccak
from sdk.agentguild_escrow_deposit import (
    Terms, Read, Listing, Hold, TOKEN, DEPOSIT, TRANSFER, lookup, job_key, assess,
)

JOB = "14415b79-93a6-4633-95ca-c5e4877e39ef"
KEY = "0x1fb6392fce84fa1e3c4f8a74e05a8d3ca2e2b8576912d79e85bc6b8a9122db4f"
CASE = "0x" + "12ab" * 10
FROM = "0x" + "05" * 20
OTHER = "0x" + "37" * 20
TX = "0x" + "bc" * 32
BLOCK = "0x" + "9a" * 32
HEAD = "0x" + "ff" * 32
T = Terms(JOB, CASE, 2000000, 9000, HEAD, FROM, 100000)
CARD = Listing(False, None)
YES = Listing(True, TX)
ZERO = "0x" + "0" * 640


def topic(addr):
    return "0x" + "0" * 24 + addr[2:]


def raw(**updates):
    fields = dict(poster=int(FROM, 16), worker=0, net=1900000, fee=100000,
                  stamp=1600000000, assigned=0, released=0, refunded=0, disputed=0, resolved=0)
    fields.update(updates)
    return "0x" + "".join(f"{x:064x}" for x in fields.values())


def sample():
    head = dict(number=hex(9000), hash=HEAD, timestamp=hex(1600000300))
    block = dict(number=hex(8910), hash=BLOCK, timestamp=hex(1600000000))
    loc = dict(transactionHash=TX, blockHash=BLOCK, blockNumber=block["number"],
               transactionIndex="0x2")
    a = dict(loc, removed=False, address=TOKEN, logIndex="0x48",
             topics=[TRANSFER, topic(FROM), topic(CASE)], data=f"0x{2000000:064x}")
    b = dict(loc, removed=False, address=CASE, logIndex="0x49",
             topics=[DEPOSIT, KEY, topic(FROM)], data=f"0x{1900000:064x}{100000:064x}")
    receipt = dict(loc, **{"from": FROM, "to": CASE}, status="0x1", logs=[a, b])
    return Read(8453, head, lookup(T), raw(), receipt, block)


class TestDeposit(unittest.TestCase):
    def expect(self, result, status):
        self.assertEqual(result["status"], status)
        self.assertIs(result["observation_only"], True)
        for key in ("authorizes_work", "authorizes_claim", "authorizes_replay",
                    "authorizes_refund", "authorizes_payment", "worker_payment_proven",
                    "job_authority_proven"):
            self.assertIs(result[key], False)
        encoded = json.dumps(result)
        for token in (TX, FROM, JOB, OTHER, HEAD, BLOCK, KEY, CASE):
            self.assertNotIn(token, encoded)
        return result

    def pair(self, status, item=None, listing=CARD, terms=T):
        x = sample() if item is None else item
        return self.expect(assess(terms, listing, x, deepcopy(x)), status)

    def test_job_key(self):
        self.assertEqual(job_key(JOB), KEY)
        self.assertEqual(lookup(T), [{"to": CASE, "data": "0x2d83549c" + KEY[2:]}, "0x2328"])
        raw_id = JOB.replace("-", "")
        for wrong in (sha3_256(raw_id.encode()).digest(), keccak(JOB.encode()),
                      keccak(bytes.fromhex(raw_id)), keccak(raw_id.upper().encode())):
            self.assertNotEqual(wrong.hex(), KEY[2:])
        for bad in (JOB.upper(), JOB + "\n", raw_id, None, JOB[:-1], "0"*36, JOB.replace("1", "１")):
            with self.assertRaises(Hold):
                job_key(bad)

    def test_unlinked(self):
        v = self.pair("deposit_despite_unfunded_listing")
        self.assertTrue(v["deposit_confirmed"] and v["poster_checked"] and v["fee_checked"])
        self.assertFalse(v["assigned"] or v["released"] or v["refunded"])
        self.assertEqual([v[k] for k in ("gross_atomic", "net_atomic", "fee_atomic")],
                         ["2000000", "1900000", "100000"])
        self.assertEqual(v["deposit_log_index"], 73)

    def test_missing_poster_and_fee_are_explicit(self):
        r = self.pair("deposit_despite_unfunded_listing",
                      terms=replace(T, expected_poster=None, expected_fee_atomic=None))
        self.assertFalse(r["poster_checked"] or r["fee_checked"])

    def test_separate_listing_flag_and_reference(self):
        self.pair("listing_and_deposit_agree", listing=YES)
        self.pair("listing_reference_missing", listing=Listing(True, None))
        self.pair("deposit_despite_unfunded_listing", listing=Listing(False, TX))
        v = self.pair("terms_conflict", listing=Listing(False, HEAD))
        self.assertEqual(v["differences"], ["transaction"])

    def test_terms_cannot_be_learned_from_the_receipt(self):
        r = self.pair("terms_conflict", listing=Listing(True, HEAD), terms=replace(
            T, gross_atomic=2000001, expected_poster=OTHER, expected_fee_atomic=50000))
        self.assertEqual(r["differences"], ["poster", "gross_atomic", "fee_atomic", "transaction"])

    def test_missing_receipt(self):
        v = replace(sample(), receipt=None, deposit_block=None)
        self.pair("receipt_needed", v)
        self.pair("receipt_needed", v, YES)
        zero = replace(v, result=ZERO)
        self.pair("empty_at_cutoff", zero)
        self.pair("listing_only", zero, YES)
        self.pair("listing_only", zero, Listing(False, TX))
        self.pair("indeterminate", replace(sample(), result=ZERO))

    def test_one_sided_data(self):
        a = sample()
        self.expect(assess(T, CARD, a, a), "indeterminate")
        for v in (None, {}, "bad", replace(a, receipt=None), replace(a, deposit_block=None),
                  replace(a, result=ZERO, receipt=None, deposit_block=None),
                  replace(a, receipt=None, deposit_block=None),
                  replace(a, result=raw(assigned=1, worker=3))):
            self.expect(assess(T, CARD, a, v), "indeterminate")

    def test_receipt_with_unknown_extra_fields_agrees(self):
        a, b = sample(), sample()
        b.receipt["irrelevant"] = "off-topic"
        self.expect(assess(T, CARD, a, b), "deposit_despite_unfunded_listing")

    def test_deposit_before_boundary(self):
        r = sample()
        r.head["timestamp"] = r.deposit_block["timestamp"]
        self.pair("deposit_despite_unfunded_listing", r)
        self.pair("indeterminate", replace(r, head=dict(r.head, timestamp=hex(1599999999))))

    def test_deposit_in_pinned_block(self):
        r = sample()
        r.head.update(r.deposit_block)
        t = replace(T, height=8910, block_hash=BLOCK)
        r = replace(r, query=lookup(t))
        self.pair("listing_and_deposit_agree", r, YES, t)
        r.head["timestamp"] = hex(1600000001)
        self.pair("indeterminate", r, YES, t)

    def test_deposit_after_boundary(self):
        t = replace(T, height=8909)
        r = sample()
        r.head["number"] = hex(t.height)
        self.pair("indeterminate", replace(r, query=lookup(t)), YES, t)

    def test_receipt_shape_and_location(self):
        for k, v in (("status", "0x0"), ("from", OTHER), ("to", OTHER), ("transactionIndex", "0x02"),
                     ("blockNumber", "0x1"), ("blockHash", HEAD), ("transactionHash", HEAD),
                     ("logs", []), ("logs", {})):
            r = sample()
            r.receipt[k] = v
            self.pair("indeterminate", r)
        for k in sample().receipt:
            r = sample()
            del r.receipt[k]
            self.pair("indeterminate", r)
        r = sample()
        r.receipt["logs"].reverse()
        self.pair("indeterminate", r)

    def test_event_substitution(self):
        for n in (0, 1):
            for k, v in (("removed", True), ("removed", 0), ("blockNumber", "0x11"),
                         ("blockHash", HEAD), ("transactionIndex", "0x3"),
                         ("transactionHash", HEAD), ("logIndex", hex(n)), ("address", OTHER),
                         ("data", f"0x{1900000:064x}"), ("blockTimestamp", "0x9"), ("topics", [])):
                r = sample()
                r.receipt["logs"][n][k] = v
                self.pair("indeterminate", r)
            for i in range(3):
                r = sample()
                r.receipt["logs"][n]["topics"][i] = HEAD
                self.pair("indeterminate", r)
            for k in sample().receipt["logs"][n]:
                r = sample()
                del r.receipt["logs"][n][k]
                self.pair("indeterminate", r)

    def test_disordered_or_malformed_views(self):
        for v in (None, "0x0", ZERO + "0", raw()[:-1], raw(net=0), raw(worker=1),
                  raw(poster=2**160), raw(assigned=2), raw(released=1), raw(stamp=0),
                  raw(assigned=1, worker=2, released=1, refunded=1), raw(net=2**256-1)):
            self.pair("indeterminate", replace(sample(), result=v))

    def test_changed_fee_same_gross(self):
        r = sample()
        self.pair("indeterminate", replace(r, result=raw(net=1950000, fee=50000)))
        r.receipt["logs"][1]["data"] = f"0x{1950000:064x}{50000:064x}"
        r = replace(r, result=raw(net=1950000, fee=50000))
        result = self.pair("terms_conflict", r, YES)
        self.assertEqual(result["differences"], ["fee_atomic"])
        self.pair("listing_and_deposit_agree", r, YES, replace(T, expected_fee_atomic=50000))

    def test_all_terminal_states_still_withhold_authority(self):
        for kwargs in (dict(refunded=1), dict(assigned=1, worker=3, released=1),
                       dict(assigned=1, worker=3, disputed=1)):
            self.pair("listing_and_deposit_agree", replace(sample(), result=raw(**kwargs)), YES)

    def test_wrong_query_or_chain(self):
        for kw in (dict(chain_id=1), dict(chain_id=8453.0), dict(head={}), dict(query=None),
                   dict(query=lookup(replace(T, escrow=OTHER))),
                   dict(query=lookup(replace(T, height=T.height+1))),
                   dict(query=lookup(replace(T, job_id="2" + JOB[1:]))), dict(query=[{}, "latest"])):
            self.pair("indeterminate", replace(sample(), **kw))
        r = sample()
        r.head["hash"] = TX
        self.pair("indeterminate", r)

    def test_invalid_trust_inputs(self):
        for kw in (dict(gross_atomic=True), dict(gross_atomic=2**256), dict(expected_fee_atomic=-1),
                   dict(height=0), dict(height=2**64), dict(escrow=TOKEN), dict(block_hash=None),
                   dict(escrow=CASE.upper()), dict(expected_poster=CASE), dict(expected_fee_atomic=T.gross_atomic)):
            self.pair("indeterminate", terms=replace(T, **kw))
        for row in (Listing(1, None), Listing(True, ""), Listing(False, OTHER), True, {}):
            self.pair("indeterminate", listing=row)


if __name__ == "__main__":
    unittest.main()
