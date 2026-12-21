"""Offline controls for a shared creator and two independent sets of workers."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import two_workers as demo
from agentguild_order import Router, Hold, TermsConflict, challenge
from agentguild_intent import IntentJournal

P, J, T, T2 = demo.BUYER, demo.JOB, demo.TERMS, demo.CHANGED


class Intent(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        pin, remote, self.commitment = demo.setup(self.base)
        self.source = self.base / "buyer.sqlite"
        self.dest = self.base / "seller.sqlite"
        self.b = IntentJournal(self.source, pin)
        self.r = Router(self.dest, remote)
        self.issuer = self.r.issuer
        self.args = (P, J, self.issuer, T)

    def reserve(self):
        key = self.b.claim_reservation(*self.args)
        return key, self.r.reserve(P, key, T)

    def recover(self):
        return self.b.recover(self.r, P, J, T, authenticated_free_lookup=True)

    def test_creator_retries_keep_one_private_key(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            result = list(pool.map(lambda _: self.b.enroll(*self.args), range(24)))
        self.assertEqual(result, [self.commitment] * 24)
        with closing(sqlite3.connect(self.source)) as db:
            k, = db.execute("SELECT intent_key FROM intents").fetchall()
        self.assertEqual(len(k[0]), 32)
        self.assertNotEqual(k[0].hex(), self.commitment)

    def test_missing_intent_or_different_principal_cannot_be_dispatched(self):
        for who, job in [(b"another", J), (P, b"missing")]:
            self.assertRaises(Hold, self.b.claim_reservation, who, job, self.issuer, T)
            self.assertRaises(Hold, self.b.recover, self.r, who, job, T, authenticated_free_lookup=True)
        self.assertEqual(demo.count(self.dest), 0)

    def test_new_principal_and_new_intent_do_not_share(self):
        other = self.b.enroll(b"another", J, self.issuer, T)
        another = self.b.enroll(P, J + b"2", self.issuer, T)
        self.assertEqual(len({self.commitment, other, another}), 3)

    def test_death_after_dispatch_before_router_contact_stays_held(self):
        self.b.claim_reservation(*self.args)
        self.assertRaises(Hold, self.b.claim_reservation, *self.args)
        self.assertRaises(Hold, self.recover)
        self.assertEqual(demo.count(self.dest), 0)

    def test_read_before_dispatch_makes_no_external_call(self):
        with patch.object(self.r, "find", side_effect=AssertionError):
            self.assertRaises(Hold, self.recover)

    def test_missing_authenticated_free_read_gate(self):
        self.reserve()
        with patch.object(self.r, "find", side_effect=AssertionError):
            for value in (None, False, 1, "yes"):
                self.assertRaises(Hold, self.b.recover, self.r, P, J, T, authenticated_free_lookup=value)

    def test_recover_and_store_no_payment_authority(self):
        key, card = self.reserve()
        observation = self.recover()
        self.assertTrue(observation["payment_hold"])
        self.assertFalse(observation["authorized_actions"])
        self.assertEqual(observation["phase"], "reserved")
        self.assertEqual(observation["order_reference"], card["order_reference"])
        self.assertEqual(observation["key_commitment"], self.commitment)
        self.assertNotIn(key.hex(), json.dumps(observation))
        with patch.object(self.r, "find", side_effect=AssertionError):
            self.assertEqual(observation, self.recover())

    def test_status_lost_after_lookup_does_not_lose_locator(self):
        self.reserve()
        with patch.object(self.r, "status", side_effect=TimeoutError):
            self.assertRaises(TimeoutError, self.recover)
        with patch.object(self.r, "find", side_effect=AssertionError):
            self.assertTrue(self.recover()["payment_hold"])

    def test_recorded_reference_skips_lookup(self):
        _, card = self.reserve()
        self.b.record_reference(*self.args, card)
        with patch.object(self.r, "find", side_effect=AssertionError):
            self.assertEqual(self.recover()["binding"], card["binding"])

    def test_unrelated_receipt_and_invalid_reply_fail_closed(self):
        key, card = self.reserve()
        foreign = self.r.reserve(P, key + b"other", T)
        self.assertRaises(Hold, self.b.record_reference, *self.args, foreign)
        mismatched = {**card, "order_reference": foreign["order_reference"]}
        self.assertRaises(Hold, self.b.record_reference, *self.args, mismatched)
        bad = self.r.status(P, card["order_reference"], challenge())
        with patch.object(self.r, "status", return_value=bad):
            self.assertRaises(Hold, self.recover)
        self.assertEqual(self.recover()["revision"], 0)

    def test_conflict_on_either_side_is_specific_and_has_no_receipt(self):
        key, receipt = self.reserve()
        for f, args in [(self.b.enroll, self.args[:3] + (T2,)),
                        (self.b.claim_reservation, self.args[:3] + (T2,)),
                        (self.r.reserve, (P, key, T2)), (self.r.find, (P, key, T2))]:
            with self.assertRaises(TermsConflict) as error:
                f(*args)
            self.assertIsInstance(error.exception, Hold)
            self.assertEqual(str(error.exception), "terms_conflict")
            self.assertNotIn(receipt["order_reference"], str(error.exception))
        self.assertEqual(self.r.find(P, key, T), receipt)
        self.assertEqual(demo.count(self.dest), 1)

    def test_unknown_key_has_no_cross_buyer_disclosure(self):
        key, _ = self.reserve()
        for args in [(b"other", key, T2), (P, key + b"novel", T2)]:
            with self.assertRaises(Hold) as error:
                self.r.find(*args)
            self.assertNotIsInstance(error.exception, TermsConflict)

    def test_unexpected_router_cannot_redirect_or_rebind(self):
        self.reserve()
        path = self.base / "elsewhere.sqlite"
        other = Router(path, Router.create(path))
        self.assertRaises(Hold, self.b.enroll, P, J, other.issuer, T)
        with patch.object(other, "find", side_effect=AssertionError):
            self.assertRaises(Hold, self.b.recover, other, P, J, T, authenticated_free_lookup=True)

    def test_history_cannot_move_back_under_a_fresh_challenge(self):
        key, card = self.reserve()
        self.r.claim(P, key, T, card)
        self.assertEqual(self.recover()["revision"], 1)
        status = self.r.status
        def stale(*args):
            return dict(status(*args), phase="reserved", revision=0)
        with patch.object(self.r, "status", side_effect=stale):
            self.assertRaises(Hold, self.recover)
        self.assertEqual(self.recover()["revision"], 1)

    def test_corrupt_file_hold_without_reserving_or_recreating(self):
        self.reserve()
        self.recover()
        with closing(sqlite3.connect(self.source)) as db, db:
            db.execute("UPDATE intents SET prior='null'")
        self.assertRaises(Hold, self.recover)
        with closing(sqlite3.connect(self.source)) as db, db:
            db.execute("UPDATE intents SET bound='not json'")
        self.assertRaises(Hold, self.recover)
        wrong = IntentJournal(self.source, "f"*64)
        self.assertRaises(Hold, wrong.claim_reservation, *self.args)
        missing = self.base / "unavailable.sqlite"
        self.assertRaises(Hold, IntentJournal(missing, "a"*64).claim_reservation, *self.args)
        self.assertFalse(missing.exists())
        self.assertEqual(demo.count(self.dest), 1)

    def test_random_key_collision_rolls_back(self):
        key, _ = self.reserve()
        with patch("agentguild_intent.secrets.token_bytes", return_value=key):
            self.assertRaises(Hold, self.b.enroll, P, J + b"2", self.issuer, T)
        self.assertEqual(self.recover()["key_commitment"], self.commitment)

    def test_public_result_matches_the_compared_processes(self):
        self.assertEqual(demo.compare(), json.loads((HERE / "comparison.json").read_bytes()))


if __name__ == "__main__":
    unittest.main()
