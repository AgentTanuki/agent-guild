import concurrent.futures
from copy import deepcopy
import multiprocessing
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from batch_example import bind, sample, proof
from agentguild_batch_journal import BatchJournal


_barrier = None


def initialize(barrier):
    global _barrier
    _barrier = barrier


def observe(values):
    path, identity, public, snapshot, claims = values
    _barrier.wait(timeout=30)
    return os.getpid(), BatchJournal(path, identity, authority=public).record(snapshot, claims)


class LocalJournal(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = Path(self.dir.name) / "private ? #.db"
        self.key = Ed25519PrivateKey.generate()
        self.pin = self.key.public_key().public_bytes_raw()
        self.identity = BatchJournal.create(self.path, authority=self.pin)
        self.book = BatchJournal(self.path, self.identity, authority=self.pin)
        self.b = bind(sample())
        self.claims = self.sign(self.b)

    def sign(self, b):
        return [proof(b, i, self.key) for i in range(5)]

    def held(self, d, reason="conflicting_evidence"):
        self.assertEqual(d["state"], "hold")
        self.assertEqual(d["reason"], reason)
        self.assertNotIn("new_statements", d)
        for k in ("authorizes_payment", "authorizes_retry", "authorizes_refund"):
            self.assertIs(d[k], False)

    def test_replay(self):
        first = self.book.record(self.b, self.claims)
        self.assertEqual((len(first["new_statements"]), first["previous_statements"]), (5, 0))
        second = self.book.record(self.b, self.claims[::-1])
        self.assertEqual((len(second["new_statements"]), second["previous_statements"]), (0, 5))

    def test_cross_process_replay(self):
        data = self.path, self.identity, self.pin, self.b, self.claims
        ctx = multiprocessing.get_context("spawn")
        with concurrent.futures.ProcessPoolExecutor(max_workers=8,
                mp_context=ctx, initializer=initialize, initargs=(ctx.Barrier(8),)) as workers:
            captures = list(workers.map(observe, [data]*24))
        self.assertEqual(len({pid for pid, _ in captures}), 8)
        rows = [result for _, result in captures]
        self.assertEqual([r["state"] for r in rows], ["all_linked"]*24)
        self.assertEqual(sorted(len(r["new_statements"]) for r in rows), [0]*23+[5])
        self.assertEqual(sum(r["previous_statements"] for r in rows), 115)

    def test_partial_arrival(self):
        self.assertEqual(len(self.book.record(self.b, self.claims[:1])["new_statements"]), 1)
        self.assertEqual(len(self.book.record(self.b, self.claims)["new_statements"]), 4)
        self.held(self.book.record(self.b, self.claims[1:]), "prior_link_missing_from_input")

    def test_no_claim_before_evidence(self):
        self.assertEqual(self.book.record(self.b, [])["state"], "unlinked")
        self.assertEqual(len(self.book.record(self.b, self.claims)["new_statements"]), 5)

    def test_bad_signature_does_not_poison(self):
        bad = deepcopy(self.claims)
        bad[-1]["signature"] = "a"*128
        self.held(self.book.record(self.b, bad), "signature")
        self.assertEqual(len(self.book.record(self.b, self.claims)["new_statements"]), 5)

    def test_same_position_new_tx(self):
        self.book.record(self.b, self.claims)
        b = deepcopy(self.b)
        b["events"][0]["tx"] = "0x"+"c"*64
        self.held(self.book.record(b, self.sign(b)))

    def test_same_event_different_run(self):
        self.book.record(self.b, self.claims)
        b = dict(self.b, run="c"*64)
        self.held(self.book.record(b, self.sign(b)))

    def test_same_tx_new_block_and_index(self):
        self.book.record(self.b, self.claims)
        b = deepcopy(self.b)
        b["events"][0].update(block="0x"+"e"*64, index=911)
        self.held(self.book.record(b, self.sign(b)))

    def test_same_ticket_different_payment_rolls_back_earlier_events(self):
        self.book.record(self.b, self.claims[-1:])
        b = deepcopy(self.b)
        b["events"][-1].update(block="0x"+"e"*64, tx="0x"+"c"*64, index=999)
        self.held(self.book.record(b, self.sign(b)))
        self.assertEqual(len(self.book.record(self.b, self.claims)["new_statements"]), 4)

    def test_forget_event_across_distinct_item_sets(self):
        self.book.record(self.b, self.claims)
        b = sample()
        for i, row in enumerate(b["items"]):
            row["ticket"] = f"{i+1:064x}"
        self.held(self.book.record(b, []), "prior_link_missing_from_input")

    def test_key_change(self):
        other = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
        alien = BatchJournal(self.path, self.identity, authority=other)
        self.held(alien.record(self.b, []), "journal_mismatch")

    def test_journal_identity(self):
        alien = BatchJournal(self.path, "x"*64, authority=self.pin)
        self.held(alien.record(self.b, self.claims), "journal_mismatch")

    def test_create_once(self):
        with self.assertRaises(FileExistsError):
            BatchJournal.create(self.path, authority=self.pin)

    def test_absence(self):
        empty = self.path.parent/"missing"
        book = BatchJournal(empty, self.identity, authority=self.pin)
        self.held(book.record(self.b, self.claims), "journal_unavailable")
        self.assertFalse(empty.exists())

    def test_stored_fields(self):
        self.book.record(self.b, self.claims)
        data = self.path.read_bytes()
        for s in [self.b["sender"], self.claims[0]["signature"], self.claims[0]["tickets"][0],
                  self.claims[0]["tx"], self.b["events"][0]["recipient"]]:
            self.assertNotIn(s.encode(), data)
        db = sqlite3.connect(self.path)
        try:
            self.assertEqual(db.execute("select count(*) from links").fetchone()[0], 5*3+9)
        finally:
            db.close()
