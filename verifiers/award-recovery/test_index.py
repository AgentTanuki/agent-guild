"""Fictional read-only inputs. Finding the reference must never count as a payment."""
from copy import deepcopy
from itertools import permutations
import json
import unittest

from example import encode, sample, tool


def base58(n, size):
    # Small positive integers with explicit leading zeroes for these fixtures.
    raw = n.to_bytes(size, "big")
    text = ""
    while n:
        n, digit = divmod(n, 58)
        text = tool.ABC[digit] + text
    return "1" * (size - len(raw.lstrip(b"\0"))) + text


class ReferenceTests(unittest.TestCase):
    def setUp(self):
        data = sample()["observation"]
        self.pin = dict(slot=118, blockhash=base58(10, 32), signature=data["signature"])
        self.scope = dict(genesis=tool.GENESIS, slot=118, commitment="finalized", first_available=100, range_at=900)
        self.header = dict(blockhash=self.pin["blockhash"], previousBlockhash=base58(9, 32),
                           blockTime=520, parentSlot=117, blockHeight=100)
        self.sigs = [base58(1, 64), data["signature"], base58(3, 64)]
        self.frame = dict(self.scope, block_at=910, block=dict(self.header, signatures=self.sigs))

    def check(self, view, reason=None, *, pin=None, now=920, age=20):
        v = encode(view) if isinstance(view, dict) else view
        p = encode(self.pin if pin is None else pin)
        old = deepcopy(view)
        r = tool.locate_reference(p, v, now=now, max_age=age)
        self.assertEqual(view, old)
        self.assertEqual(r["state"], "hold")
        self.assertEqual(r["new_observations"], 0)
        for key in [*tool.NO, "authorizes_read", "proves_execution"]:
            self.assertIs(r[key], False)
        self.assertNotIn("facts", r)
        self.assertNotIn(self.pin["signature"], json.dumps(r))
        if reason is not None:
            self.assertEqual(r["reason"], reason)
        else:
            self.assertNotIn(r["reason"], ("listed_execution_unknown", "absent_from_supplied_list"))
        return r

    def test_lower_limit_is_not_a_positive_lookup(self):
        self.check(self.scope, "no_block_read")
        self.check(dict(self.scope, first_available=118), "no_block_read")
        self.check(dict(self.scope, first_available=119), "outside_reported_history")
        self.check(dict(self.frame, first_available=119), "inconsistent_history")
        self.check(dict(self.frame, first_available=119, block=None), "outside_reported_history")

    def test_no_block_and_no_list(self):
        self.check(dict(self.frame, block=None), "block_not_returned")
        self.check(dict(self.frame, block=self.header), "header_only")
        del self.frame["block"]
        self.check(self.frame, "view_keys")

    def test_located_or_absent_only_in_this_input(self):
        for order in permutations(self.sigs):
            f = dict(self.frame, block=dict(self.header, signatures=list(order)))
            r = self.check(f, "listed_execution_unknown")
            self.assertEqual(r["count"], 3)
            self.assertEqual(r["position"], order.index(self.pin["signature"]))
            other = dict(self.pin, signature=base58(5, 64))
            r = self.check(f, "absent_from_supplied_list", pin=other)
            self.assertNotIn("position", r)

    def test_clock_and_range(self):
        self.check(self.frame, "listed_execution_unknown", now=910, age=10)
        self.check(self.frame, "range_time", now=910, age=9)
        self.check(self.frame, "block_time", now=909)
        self.check(dict(self.frame, block_at=899), "block_time")
        self.check(dict(self.frame, range_at=921), "range_time")
        for val in (-1, True, "20", None, 2 ** 64, 0.1):
            self.check(self.frame, now=val)
            self.check(self.frame, age=val)
            for k in ("range_at", "block_at", "slot", "first_available"):
                self.check(dict(self.frame, **{k:val}))

    def test_unrelated_sources_and_unbound_context(self):
        for k, val in (("commitment", "processed"), ("slot", 119), ("genesis", "test"), ("extra", None)):
            self.check(dict(self.frame, **{k:val}))
        for k, val in (("blockhash", base58(11, 32)), ("parentSlot", 118), ("blockHeight", -1),
                       ("previousBlockhash", self.pin["blockhash"]), ("blockTime", 12.0),
                       ("transactions", []), ("blockTime", True)):
            self.check(dict(self.frame, block=dict(self.frame["block"], **{k:val})))
        for k in self.pin:
            self.check(self.frame, pin={j:v for j,v in self.pin.items() if j != k})
        for k, val in (("signature", "1"*64), ("slot", 0), ("blockhash", "1"*32), ("other", "a")):
            self.check(self.frame, pin=dict(self.pin, **{k:val}))

    def test_invalid_lists_and_duplicate_target(self):
        for s in (None, False, 1, {}, [], "abc", ["invalid"], self.sigs * 2, self.sigs + [None],
                  self.sigs + ["1"*64], self.sigs + self.sigs[:1], [base58(1, 64)] * 2501):
            self.check(dict(self.frame, block=dict(self.header, signatures=s)))

    def test_missing_or_duplicate_keys(self):
        for k in self.frame:
            self.check({j:v for j,v in self.frame.items() if j != k})
        for k in self.header:
            b = {j:v for j,v in self.frame["block"].items() if j != k}
            self.check(dict(self.frame, block=b))
        raw = encode(self.frame)
        for blob in (raw[:-1], b"{}", b"null", b"", b"["*1200, b"\xff", b"0"*262145,
                     raw[:-1]+b',"slot":118}', raw[:-1]+b',"slot":NaN}'):
            self.check(blob)

    def test_bound(self):
        cases = [base58(i, 64) for i in range(1, 2500)] + [self.pin["signature"]]
        r = self.check(dict(self.frame, block=dict(self.header, signatures=cases)), "listed_execution_unknown")
        self.assertEqual(r["position"], 2499)
        self.check(dict(self.frame, block=dict(self.header, signatures=cases+[base58(2500,64)])), "list_size")


if __name__ == "__main__":
    unittest.main()
