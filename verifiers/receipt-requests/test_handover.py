"""Check the HTTP binding and the same two journals used in AG recovery."""
import asyncio
import copy
from itertools import permutations
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from handover import (CREATED, EXPIRES, Hold, check_request, components, demo,
                      examine, load, request_pin, sorted_pairs)
from agentguild_handoff import HandoffJournal, pin_admission, verify_conflict
from agentguild_purchase import PurchaseJournal, Hold as PurchaseHold


class PinTests(unittest.TestCase):
    def setUp(self):
        self.doc = load()
        self.a, self.b = (self.doc["requests"][label] for label in "AB")
        self.fields = components(self.a)
        self.pa, self.pb = request_pin(**self.fields), request_pin(**components(self.b))

    def test_vector(self):
        result = demo()
        self.assertEqual(result["request_pins"], {
            "A": "2801f1bbf84d90cc14948594071e4a139210a0097d5ef6f61b8eae832f7cb9c5",
            "B": "516a55219f1b25139e11964dc62c1efd32996174507e1a171d3d1a6dc545cd56"})
        self.assertEqual({k: v["result"] for k, v in result["cases"].items()}, {
            "as_sent_A": "matched_for_review", "as_sent_B": "hold_mismatch",
            "B_pairs_sorted": "hold_original", "lost_pin": "hold_original",
            "lost_request": "hold_original", "A_at_expiry": "hold_time"})
        for row in result["cases"].values():
            for k in ("authorizes_payment", "authorizes_replay", "proves_delivery", "proves_settlement"):
                self.assertIs(row[k], False)

    def test_same_signature_wrong_intent(self):
        row = examine(self.doc, sorted_pairs(self.b), self.pb, clock=CREATED)
        self.assertEqual(row["at_review"], "request_matches")
        self.assertEqual(row["local"], "hold")
        self.assertEqual(row["result"], "hold_original")

    def test_reviewer_chooses_time(self):
        for at in (None, False, CREATED - 1, EXPIRES, EXPIRES + 1, float(CREATED)):
            row = examine(self.doc, self.a, self.pa, clock=at)
            self.assertEqual(row["at_fixture"], "request_matches")
            self.assertEqual(row["result"], "hold_time")
        for at in (CREATED, EXPIRES - 1):
            self.assertEqual(examine(self.doc, self.a, self.pa, clock=at)["result"], "matched_for_review")

    def test_signature_still_required(self):
        d = copy.deepcopy(self.doc)
        d["response"]["body"] += "\n"
        self.assertEqual(examine(d, self.a, self.pa, clock=CREATED)["result"], "hold_mismatch")

    def test_all_fields(self):
        check_request(self.pa, **self.fields)
        for key in self.fields:
            other = dict(self.fields)
            del other[key]
            with self.assertRaises(Hold):
                check_request(self.pa, **other)
            for changed in (self.fields[key] + b"X", None, bytearray(self.fields[key])):
                with self.assertRaises(Hold):
                    check_request(self.pa, **{**self.fields, key: changed})
        with self.assertRaises(Hold):
            check_request(self.pa, **self.fields, extra=b"unexpected")
        for missing in (None, b"", self.pa[:31], self.pa.hex(), bytearray(self.pa), False):
            with self.assertRaises(Hold):
                check_request(missing, **self.fields)

    def test_exact_octets(self):
        base = b"https://seller.example/report?"
        values = (b"item=x%20y", b"item=x+y", b"item=~", b"item=%7E", b"item=%7e",
                  b"item", b"item=", b"item=&", b"", b"item=x&item=x", b"item=x")
        targets = [base + q for q in values] + [base[:-1]]
        pins = {request_pin(**{**self.fields, "target_uri": target}) for target in targets}
        self.assertEqual(len(pins), len(targets))
        hashes = {request_pin(**{**self.fields, "body": data})
                  for data in (b"", b"\x00", b"\x80", b"a\n", b"a", b"a\r\n")}
        self.assertEqual(len(hashes), 6)

    def test_profile(self):
        for key in ("method", "target_uri", "accept", "accept_encoding", "content_type"):
            for bad in (b"", b"\n", b"x\r\ny", b"a b", b"x"*8193, b"\x80"):
                with self.assertRaises(Hold):
                    request_pin(**{**self.fields, key: bad})
        for target in (b"http://seller.example/", b"https://seller.example/#x",
                       b"https://someone@seller.example/", b"https:///a", b"https://x/a\\b"):
            with self.assertRaises(Hold):
                request_pin(**{**self.fields, "target_uri": target})

    def test_pair_order(self):
        base = b"https://seller.example/report?"
        values = (b"item=a", b"item=b", b"item=c", b"item=d", b"item=e", b"item=f")
        candidates = [base + b"&".join(k) for k in permutations(values)]
        self.assertEqual(len({request_pin(**{**self.fields, "target_uri": target})
                              for target in candidates}), 720)
        self.assertEqual(len({tuple(sorted(k)) for k in permutations(values)}), 1)

    def test_pins_are_private_by_default(self):
        with self.assertRaises(Hold) as ctx:
            check_request(self.pa, **{**self.fields, "body": b"private value"})
        self.assertEqual(str(ctx.exception), "request changed")

    def test_receiving_worker(self):
        with TemporaryDirectory() as folder:
            db = Path(folder) / "worker"
            identity = HandoffJournal.create(db)
            first = HandoffJournal(db, identity)
            account, key = b"synthetic", b"op"
            receipt = first.admit(account, key, self.pb)
            pin = pin_admission(receipt, principal=account, operation=key, original=self.pb)
            next_worker = HandoffJournal(db, identity)
            row = next_worker.lookup(account, key, self.pa)
            self.assertEqual(row["state"], "request_conflict")
            self.assertTrue(verify_conflict(row, pinned_binding=pin, principal=account,
                                            operation=key, original=self.pb, presented=self.pa))
            self.assertEqual(next_worker.lookup(account, key, self.pb), receipt)

    def test_buying_worker(self):
        seen = []

        async def issue():
            seen.append(1)
            return b"synthetic"

        async def persist(data):
            seen.append(data)

        with TemporaryDirectory() as folder:
            db = Path(folder) / "buyer"
            identity = PurchaseJournal.create(db)
            buyer = PurchaseJournal(db, identity)
            key, terms = b"op", b"terms"
            result = asyncio.run(buyer.prepare(key, self.pb, terms, issue=issue, persist=persist))
            other = PurchaseJournal(db, identity)
            with self.assertRaises(PurchaseHold):
                other.original_only(key, self.pa, terms, result, seller_replay_verified=True)
            with self.assertRaises(PurchaseHold):
                other.original_only(key, self.pb, terms, result)
            with self.assertRaises(PurchaseHold):
                asyncio.run(other.prepare(key, self.pa, terms, issue=issue, persist=persist))
            self.assertEqual(seen, [1, b"synthetic"])
            other.finish(key, self.pb, terms, result)


if __name__ == "__main__":
    unittest.main()
