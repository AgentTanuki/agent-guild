"""Synthetic lost acknowledgement and restored-copy cases. Standard library only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from itertools import permutations
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from sdk.agentguild_refund_sequence import (
    Delivery, Hold, Plan, Stream, deliver, initialize_ordered, inspect, recorded,
)


def pin(value):
    return sha256(value.encode("ascii")).hexdigest()


S = Stream(Plan(pin("case"), (("A", 2), ("B", 1), ("C", 1))),
           pin("verified protocol"), 10, "contiguous")


def entry(i, units=1):
    key = "XYZW"[i - 10]
    return Delivery(S.root, i, pin(key), pin("proof-" + key + "-" + str(units)), units)


X, Y, Z, W = map(entry, range(10, 14))
OTHER = replace(Z, sequence=11)
BAD = (OTHER, replace(Y, event=Z.event), replace(Y, receipt=Z.receipt), replace(Y, units=2))


def database(path):
    """Compare actual bindings, assignments, checkpoint and quarantine marker."""
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True)) as db:
        return (db.execute("SELECT * FROM inbox ORDER BY seq").fetchall(),
                db.execute("SELECT root, checkpoint, conflict FROM stream").fetchone())


class Lookup(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.path = self.new("journal")

    def new(self, name):
        path = self.folder/name
        initialize_ordered(path, S)
        return path

    def child(self, operation, path, index=0):
        file = Path(__file__).resolve()
        return subprocess.run([sys.executable, "-B", "-S", str(file), operation, str(path), str(index)],
                              cwd=file.parents[2], env={**os.environ, "PYTHONPATH": "."},
                              check=True, timeout=20, capture_output=True, text=True).stdout.strip()

    def test_no_missing_receipt_is_created(self):
        a = database(self.path)
        with self.assertRaisesRegex(Hold, "no committed binding"):
            recorded(self.path, S, X)
        self.assertEqual(database(self.path), a)
        missing = self.folder/"absent"
        with self.assertRaises(Hold):
            recorded(missing, S, X)
        self.assertFalse(missing.exists())

    def test_pending_is_not_committed_even_above_earlier_gaps(self):
        for r in (X, W):
            deliver(self.path, S, r)
        before = database(self.path)
        for candidate in (Y, Z, W):
            with self.assertRaisesRegex(Hold, "no committed binding"):
                recorded(self.path, S, candidate)
        self.assertEqual(before, database(self.path))
        self.assertEqual(recorded(self.path, S, X).increment, (1, 0, 0))

    def test_read_only_mismatch_does_not_quarantine_or_write(self):
        deliver(self.path, S, X)
        deliver(self.path, S, Y)
        before = self.path.read_bytes()
        for r in BAD:
            with self.assertRaisesRegex(Hold, "sequence binding conflict"):
                recorded(self.path, S, r)
        self.assertEqual(recorded(self.path, S, Y).increment, (0, 1, 0))
        self.assertEqual(before, self.path.read_bytes())

    def test_after_restart_exact_replay_then_authenticated_conflict(self):
        for i, conflict in enumerate(BAD):
            with self.subTest(conflict=conflict):
                path = self.new(str(i))
                deliver(path, S, X)
                done = deliver(path, S, Y)
                original, (root, checkpoint, conflict) = database(path)
                self.assertIsNone(conflict)
                self.assertEqual(done.first_missing, 12)
                self.assertEqual(self.child("exact", path), checkpoint)
                self.assertEqual(database(path), (original, (root, checkpoint, None)))
                self.assertEqual(self.child("conflict", path, i), "held")
                lines, after = database(path)
                self.assertEqual((lines, after[:2]), (original, (root, checkpoint)))
                self.assertIsNotNone(after[2])
                for f in (inspect, deliver, recorded):
                    with self.assertRaises(Hold):
                        f(path, S, *(() if f is inspect else (Y,)))
                self.assertEqual((lines, after), database(path))

    def test_lost_binding_holds_even_with_old_header(self):
        for r in X, Y, Z:
            deliver(self.path, S, r)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("DELETE FROM inbox WHERE seq=11")
            db.commit()
        damaged = database(self.path)
        for r in Y, OTHER:
            with self.assertRaisesRegex(Hold, "inconsistent"):
                recorded(self.path, S, r)
            with self.assertRaisesRegex(Hold, "inconsistent"):
                deliver(self.path, S, r)
        self.assertEqual(damaged, database(self.path))

    def test_consistent_old_copy_cannot_answer_the_missing_position(self):
        deliver(self.path, S, X)
        old = self.folder/"prior"
        with closing(sqlite3.connect(self.path)) as src, closing(sqlite3.connect(old)) as dst:
            src.backup(dst)
        deliver(self.path, S, Y)
        saved = recorded(self.path, S, Y)
        self.assertFalse(saved.compared_to_pin)
        before = database(old)
        for r in (Y, OTHER):
            with self.assertRaisesRegex(Hold, "no committed binding"):
                recorded(old, S, r, expected_prefix=saved.prefix_digest)
        self.assertEqual(database(old), before)

    def test_identical_totals_and_event_can_hide_different_beneficiaries(self):
        other = self.new("alt")
        for db, a, b in ((self.path, 1, 2), (other, 2, 1)):
            for r in (entry(10, a), Y, entry(12, b)):
                final = deliver(db, S, r)
            self.assertEqual((final.state, final.totals), ("complete", (2, 1, 1)))
        one, two = (recorded(db, S, Y) for db in (self.path, other))
        self.assertEqual((one.increment, two.increment), ((0, 1, 0), (1, 0, 0)))
        self.assertNotEqual(one.prefix_digest, two.prefix_digest)
        before = database(other)
        with self.assertRaisesRegex(Hold, "different committed prefix"):
            recorded(other, S, Y, expected_prefix=one.prefix_digest)
        self.assertEqual(database(other), before)

    def test_pin_also_checks_predecessor_evidence_with_same_allocation(self):
        other = self.new("replaced")
        for path, x in ((self.path, X), (other, replace(X, receipt=pin("different proof")))):
            deliver(path, S, x)
            deliver(path, S, Y)
        one, two = (recorded(db, S, Y) for db in (self.path, other))
        self.assertEqual(one.increment, two.increment)
        with self.assertRaises(Hold):
            recorded(other, S, Y, expected_prefix=one.prefix_digest)

    def test_prefix_is_independent_of_later_deliveries_and_arrival_order(self):
        deliver(self.path, S, X)
        pin11 = deliver(self.path, S, Y).checkpoint
        for n, order in enumerate(permutations((X, Y, Z, W))):
            db = self.new(str(n))
            seen = set()
            for r in order:
                view = deliver(db, S, r)
                seen.add(r.sequence)
                if {10, 11} <= seen:
                    a = recorded(db, S, Y, expected_prefix=pin11)
                    self.assertEqual((a.sequence, a.event, a.increment), (11, Y.event, (0, 1, 0)))
                    self.assertTrue(a.compared_to_pin)
                    self.assertFalse(a.authorizes_payment)
                    if len(seen) > 2:
                        self.assertNotEqual(a.prefix_digest, view.checkpoint)
                else:
                    with self.assertRaises(Hold):
                        recorded(db, S, Y, expected_prefix=pin11)

    def test_missing_or_invalid_pin_is_not_a_match(self):
        deliver(self.path, S, X)
        for digest in (None, False, 0, "", "a"*63, "a"*65, b"a"*64, pin("other")):
            with self.assertRaises(Hold):
                recorded(self.path, S, X, expected_prefix=digest)
        with self.assertRaises(Hold):
            recorded(self.path, S, replace(X, stream=pin("other")))

    def test_parallel_readers_produce_no_new_entries(self):
        deliver(self.path, S, X)
        deliver(self.path, S, Y)
        before = database(self.path)
        def check(i):
            try:
                return recorded(self.path, S, (Y, OTHER)[i % 2]).increment
            except Hold as e:
                self.assertEqual(str(e), "sequence binding conflict")
                return None
        with ThreadPoolExecutor(max_workers=8) as pool:
            answers = list(pool.map(check, range(32)))
        self.assertEqual(answers, [(0, 1, 0), None]*16)
        self.assertEqual(database(self.path), before)


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] in ("exact", "conflict"):
        path = Path(sys.argv[2])
        if sys.argv[1] == "exact":
            view = deliver(path, S, Y)
            if view.first_missing != 12 or view.totals != (1, 1, 0) or view.attributions[1] != (11, Y.event, (0, 1, 0)):
                raise RuntimeError("changed prior binding")
            print(view.checkpoint)
        else:
            try:
                deliver(path, S, BAD[int(sys.argv[3])])
            except Hold as e:
                if str(e) != "source conflict requires reconciliation":
                    raise
                print("held")
            else:
                raise RuntimeError("accepted conflict")
    else:
        unittest.main()
