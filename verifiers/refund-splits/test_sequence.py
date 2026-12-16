"""Synthetic ordered observations. No network calls or live receipts."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from hashlib import sha256
from itertools import permutations
from pathlib import Path
from threading import Barrier
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from sdk.agentguild_refund_sequence import (
    CAPACITY, Delivery, Hold, Plan, Stream, deliver, initialize_ordered, inspect,
)


def pin(name):
    return sha256(name.encode("ascii")).hexdigest()


PLAN = Plan(pin("case"), (("A", 2), ("B", 1), ("C", 1)))
SOURCE = Stream(PLAN, pin("verified protocol"), 10, "contiguous")
X, Y, Z, W = [Delivery(SOURCE.root, i, pin(name), pin("receipt-" + name), 1)
              for i, name in enumerate("XYZW", 10)]


class Ordered(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.path = self.base/"journal"
        initialize_ordered(self.path, SOURCE)

    def send(self, item):
        return deliver(self.path, SOURCE, item)

    def test_hold_first_seen_above_gap(self):
        early = self.send(Y)
        self.assertEqual(early.state, "waiting_for_predecessor")
        self.assertEqual(early.first_missing, 10)
        self.assertEqual(early.pending, (11,))
        self.assertEqual(early.totals, (0, 0, 0))
        self.assertEqual(early.attributions, ())
        self.assertEqual(early, inspect(self.path, SOURCE))
        self.assertEqual(early, self.send(Y))
        self.assertFalse(early.authorizes_payment)

    def test_mapping_after_gap_and_duplicate(self):
        self.send(Y)
        after = self.send(X)
        self.assertEqual(after.attributions, ((10, X.event, (1, 0, 0)), (11, Y.event, (0, 1, 0))))
        self.assertEqual(after.totals, (1, 1, 0))
        self.assertEqual(after.first_missing, 12)
        self.assertEqual(after, self.send(X))
        self.assertEqual(after, self.send(Y))
        ordered = self.base/"ordered"
        initialize_ordered(ordered, SOURCE)
        deliver(ordered, SOURCE, X)
        self.assertEqual(after, deliver(ordered, SOURCE, Y))

    def test_all_four_item_schedules(self):
        exactly = set()
        for n, order in enumerate(permutations((X, Y, Z, W))):
            path = self.base/str(n)
            initialize_ordered(path, SOURCE)
            seen = set()
            for item in order:
                seen.add(item.sequence)
                progress = deliver(path, SOURCE, item)
                self.assertEqual(deliver(path, SOURCE, item), progress)
                missing = min(set(range(10, 15)) - seen)
                self.assertEqual(tuple(x[0] for x in progress.attributions), tuple(range(10, missing)))
                self.assertEqual(progress.pending, tuple(sorted(i for i in seen if i > missing)))
                self.assertFalse(progress.authorizes_payment)
            self.assertEqual(progress.totals, PLAN.weights)
            self.assertEqual(progress.state, "complete")
            self.assertIsNone(progress.first_missing)
            exactly.add(progress)
        self.assertEqual(len(exactly), 1)

    def test_recipient_after_middle_gap(self):
        self.send(X)
        part = self.send(W)
        self.assertEqual(part.totals, (1, 0, 0))
        self.assertEqual(part.first_missing, 11)
        self.assertEqual(part.pending, (13,))
        self.send(Y)
        self.assertEqual(self.send(Z).state, "complete")

    def test_multi_unit_chunk(self):
        self.send(replace(Y, units=3))
        a = self.send(X)
        self.assertEqual(a.state, "complete")
        self.assertEqual(a.attributions[1][2], (1, 1, 1))

    def test_must_pin_contiguity(self):
        for policy in ("sortable", "clock", "contiguous ", None, 1):
            with self.assertRaises(Hold):
                replace(SOURCE, numbering=policy)

    def test_bind_plan_source_and_start(self):
        self.send(Y)
        for changed in (replace(SOURCE, authority=pin("other")), replace(SOURCE, initial=11),
                        replace(SOURCE, plan=replace(PLAN, shares=(("A", 1), ("B", 2), ("C", 1))))):
            with self.assertRaises(Hold):
                inspect(self.path, changed)
            with self.assertRaises(Hold):
                self.send(replace(X, stream=changed.root))
        self.assertEqual(self.send(X).totals, (1, 1, 0))

    def test_no_invalid_range_or_boolean(self):
        for seq in (9, 10+CAPACITY, True, 10.0, -1):
            with self.assertRaises(Hold):
                self.send(replace(X, sequence=seq))
        self.assertFalse(inspect(self.path, SOURCE).attributions)

    def test_pending_conflicts_quarantine_future_delivery(self):
        for i, conflict in enumerate((replace(Y, units=2), replace(Y, receipt=pin("q")),
                                      replace(Y, sequence=12), replace(Z, receipt=Y.receipt),
                                      replace(Z, event=Y.event), replace(Z, sequence=11))):
            path = self.base/str(i)
            initialize_ordered(path, SOURCE)
            deliver(path, SOURCE, Y)
            with self.assertRaisesRegex(Hold, "source conflict"):
                deliver(path, SOURCE, conflict)
            for item in [X, Y, Z]:
                with self.assertRaisesRegex(Hold, "source conflict"):
                    deliver(path, SOURCE, item)
            with self.assertRaises(Hold):
                inspect(path, SOURCE)

    def test_conflict_after_completion(self):
        self.send(replace(X, units=4))
        with self.assertRaises(Hold):
            self.send(Y)
        with self.assertRaises(Hold):
            inspect(self.path, SOURCE)

    def test_file_missing_or_already_exists(self):
        with self.assertRaises(Hold):
            initialize_ordered(self.path, SOURCE)
        q = self.base/"different"
        with self.assertRaises(Hold):
            deliver(q, SOURCE, X)
        self.assertFalse(q.exists())

    def test_storage_damage(self):
        self.send(X)
        db = sqlite3.connect(self.path)
        try:
            db.execute("UPDATE inbox SET delta='[0, 1, 0]'")
            db.commit()
        finally:
            db.close()
        with self.assertRaises(Hold):
            self.send(Y)

    def test_eight_concurrent_reporters(self):
        barrier = Barrier(8)
        def worker(i):
            barrier.wait(timeout=20)
            return self.send((W, Z, Y, X)[i % 4])
        with ThreadPoolExecutor(max_workers=8) as pool:
            rows = list(pool.map(worker, range(8)))
        self.assertTrue(all(not row.authorizes_payment for row in rows))
        snapshot = inspect(self.path, SOURCE)
        self.assertEqual(snapshot.state, "complete")
        self.assertEqual([v[1] for v in snapshot.attributions], [d.event for d in (X, Y, Z, W)])
        self.assertEqual(snapshot, self.send(Y))

    def test_exit_while_draining(self):
        before = self.send(Y)
        for stage in ("before", "after"):
            script = Path(__file__).resolve()
            child = subprocess.run([sys.executable, str(script), stage, str(self.path)],
                                   cwd=script.parents[2], env={**os.environ, "PYTHONPATH": "."},
                                   timeout=25)
            self.assertEqual(child.returncode, 71)
            observed = inspect(self.path, SOURCE)
            if stage == "before":
                self.assertEqual(before, observed)
            else:
                self.assertEqual(observed.totals, (1, 1, 0))
                self.assertEqual(observed, self.send(X))


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] in ("before", "after"):
        original = sqlite3.connect

        class Interrupted(sqlite3.Connection):
            def commit(self):
                if sys.argv[1] == "after":
                    super().commit()
                os._exit(71)

        sqlite3.connect = lambda *a, **kw: original(*a, **kw, factory=Interrupted)
        deliver(sys.argv[2], SOURCE, X)
        raise RuntimeError("no interrupt")
    unittest.main()
