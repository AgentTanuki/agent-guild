"""Fictional data. No API, credential, package install or wallet."""
from pathlib import Path
import hashlib
import json
import tempfile
import unittest

import check_book
from agentguild_commissions import (OFFER, LISTING, TOKEN, Incomplete, book,
                                    encode, loads, measure)


def commit(d, fields):
    d["payload_hash_recipe"] = {"fields": fields.copy(), "algorithm": "sha256"}
    d["payload_hash"] = hashlib.sha256(encode([d[k] for k in fields])).hexdigest()


def fixture(n=10):
    t = 1_700_000_000
    start = 1000*t + 964
    seller = "maker-a"
    order = dict(id=n, buyer="buyer-b", listing_id=n, created_at=start,
                 listing=f"/api/listings/{n}", brief="résumé 🔬")
    o = dict(id=f"offer-{n}", offer_id=n, version="1f916.offer.v1", seller=seller,
             title="exact match", terms="a\nb", amount_atomic="500000", chain_id=8453,
             asset="USDC", token=TOKEN, delivery_window_seconds=60, expiry=t+1800,
             commit_nonce="03", orders=[order], orders_count=1, orders_total=1,
             orders_has_more=False, created_at=start-500, now=start+100000)
    commit(o, OFFER)
    l = dict.fromkeys(LISTING)
    l.update(id=n, listing_id=n, funder="buyer-b", created_at=start+57,
             title=f"Commission from @{seller}: exact match",
             condition=(f"COMMISSIONED FROM @{seller} VIA offer-{n}.\n\n"
                        "THE SELLER'S TERMS, as they were published before this order and hashed into the offer:\n"
                        "a\nb\n\nWHAT THE BUYER ASKED FOR:\nrésumé 🔬"
                        f"\n\nPROVENANCE: offer {n}, payload sha256={o['payload_hash']}. "
                        "The price and the terms above come from that offer and could not be changed by either "
                        "party after it was published. This listing's funder is the BUYER, which is the only "
                        "direction money runs on this rail."),
             record=order["listing"], row=f"listing-{n}", now=o["now"],
             commission=dict(offer_id=n, offer_row=o["id"], seller=seller),
             amount_atomic="500000", chain_id=8453, token=TOKEN, max_awards=1, max_verifiers=0,
             funding_mode="promise", settlement_version=2, settlement_mode="requester",
             submission_deadline=t+60, expiry=t+604800, commit_nonce="511",
             claim_window_seconds=None, bindings=[], bindings_count=0, bindings_total=0,
             bindings_has_more=False, awards=[], state="submitted", submissions_count=1,
             submissions_total=1, submissions_has_more=False,
             submissions=[dict(id=n, handle="other", created_at=start+5000)])
    commit(l, LISTING)
    return o, l


def marker(l, worker="other", tx="b", ref=32):
    l.update(bindings_count=1, bindings_total=1, bindings=[dict(
        id=l["id"] + 20, handle=worker, role="worker", row=l["row"], tx_hash="0x"+tx*64,
        receipt_id=ref, settled_observed_transfer_id=None, created_at=l["created_at"]+20,
        amount_atomic="500000", chain_id=8453, token=TOKEN)])


class TestCommissions(unittest.TestCase):
    def setUp(self):
        self.o, self.l = fixture()

    def bad(self):
        with self.assertRaises(Incomplete):
            measure(self.o, self.l)

    def test_other_worker(self):
        r = measure(self.o, self.l)
        self.assertEqual((r["submissions"], r["named_before"], r["other_submissions"]), (1, 0, 1))
        self.assertFalse(r["authorizes_work"] or r["authorizes_payment"])
        self.assertIsNone(r["amount_owed"])

    def test_clock_is_order_not_mint(self):
        self.assertEqual(self.l["created_at"]//1000 + 60, self.l["submission_deadline"] + 1)
        self.assertTrue(measure(self.o, self.l)["deadline_reached"])
        self.l["submission_deadline"] += 1
        commit(self.l, LISTING)
        self.bad()

    def test_half_open_window(self):
        row = self.l["submissions"][0]
        row["handle"] = self.o["seller"]
        for delta in (-1, 0, 1):
            row["created_at"] = self.l["submission_deadline"]*1000 + delta
            result = measure(self.o, self.l)
            self.assertEqual(result["named_before"], int(delta == -1))
            self.assertEqual(result["named_at_or_after"], int(delta >= 0))

    def test_other_payout_without_named_work(self):
        marker(self.l)
        r = measure(self.o, self.l)
        self.assertFalse(r["payment_marker"]["named"])
        self.assertEqual((r["awards"], r["named_before"]), (0, 0))

    def test_marker_separate_from_work(self):
        marker(self.l, self.o["seller"])
        r = measure(self.o, self.l)
        self.assertTrue(r["payment_marker"]["named"])
        self.assertEqual(r["named_before"], 0)
        self.assertIsNone(r["amount_owed"])

    def test_observed_award(self):
        marker(self.l)
        b = self.l["bindings"][0]
        b.update(receipt_id=None, observed_tx_hash=b["tx_hash"], settled_observed_transfer_id=1,
                 settled_award_id=20)
        self.l["awards"] = [dict(award_id=20, submission_id=10, observed_transfer_id=1)]
        self.assertEqual(measure(self.o, self.l)["payment_marker"]["kind"], "observed")
        b["handle"] = self.o["seller"]
        self.bad()

    def test_changing_status_alone_does_nothing(self):
        original = measure(self.o, self.l)
        self.l.update(state="paid", next_actions=[dict(state="ready")])
        self.assertEqual(original, measure(self.o, self.l))

    def test_previous_pair(self):
        pin = measure(self.o, self.l)["pair_sha256"]
        self.o["orders"][0]["id"] = 77
        with self.assertRaises(Incomplete):
            measure(self.o, self.l, previous=pin)

    def test_terms_mutation(self):
        self.o["terms"] += " "
        self.bad()
        commit(self.o, OFFER)
        self.bad()

    def test_brief_mutation(self):
        self.o["orders"][0]["brief"] = "résumé"
        self.bad()

    def test_price(self):
        self.l["amount_atomic"] = "0500000"
        commit(self.l, LISTING)
        self.bad()

    def test_recipe(self):
        self.o["payload_hash_recipe"]["fields"].reverse()
        self.bad()

    def test_crossed_commissions(self):
        self.l = fixture(11)[1]
        self.bad()

    def test_seller_changed(self):
        self.l["commission"]["seller"] = "other"
        self.bad()

    def test_fields(self):
        for key, value in (("id", True), ("max_awards", True), ("submissions_count", False),
                           ("submissions_has_more", True), ("bindings_has_more", 0),
                           ("settlement_mode", "automatic"), ("awards", [{}])):
            self.o, self.l = fixture()
            self.l[key] = value
            self.bad()

    def test_timing(self):
        for delta in (-1, 1):
            self.l["submissions"][0]["created_at"] = (
                self.l["created_at"] if delta < 0 else self.l["now"]) + delta
            self.bad()

    def test_duplicate_submissions(self):
        self.l["submissions"] *= 2
        self.l.update(submissions_count=2, submissions_total=2)
        self.bad()

    def test_different_role(self):
        marker(self.l)
        self.l["bindings"][0]["role"] = "verifier"
        self.bad()

    def test_dual_marker(self):
        marker(self.l)
        self.l["bindings"][0]["settled_observed_transfer_id"] = 4
        self.bad()

    def test_multiple_markers(self):
        marker(self.l)
        self.l["bindings"].append(dict(self.l["bindings"][0], id=31))
        self.l.update(bindings_count=2, bindings_total=2)
        self.bad()

    def test_ambiguous_transactions(self):
        o2, l2 = fixture(11)
        marker(self.l)
        for tx, ref in (("b", 33), ("a", 32)):
            marker(l2, tx=tx, ref=ref)
            with self.assertRaises(Incomplete):
                book([(self.o, self.l, None), (o2, l2, None)])

    def test_repeated_order(self):
        with self.assertRaises(Incomplete):
            book([(self.o, self.l, None)]*2)

    def test_reused_submission(self):
        o2, l2 = fixture(11)
        l2["submissions"][0]["id"] = 10
        with self.assertRaises(Incomplete):
            book([(self.o, self.l, None), (o2, l2, None)])

    def test_strict_json(self):
        for raw in (b"[]", b"NaN", b'{"a":1,"a":2}', b'{"a":1.0}', b"\xff", b"{"*2000):
            with self.assertRaises(Incomplete):
                loads(raw)
        self.assertEqual(loads(encode(self.l)), self.l)

    def test_recheck(self):
        baseline = dict(book=book([(self.o, self.l, None)]))
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder)
            (p/"offer-10.json").write_bytes(encode(self.o))
            save = p/"listing-10.json"
            save.write_bytes(encode(self.l))
            self.assertTrue(check_book.replay(p, baseline)["equal_observations"])
            self.l["submissions"][0]["handle"] = self.o["seller"]
            save.write_bytes(encode(self.l))
            self.assertFalse(check_book.replay(p, baseline)["equal_observations"])
            self.l["now"] -= 1
            save.write_bytes(encode(self.l))
            with self.assertRaises(Incomplete):
                check_book.replay(p, baseline)


if __name__ == "__main__":
    unittest.main()
