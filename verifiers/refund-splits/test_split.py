"""Offline tests. No external receipts or payment effects."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from itertools import product
from pathlib import Path
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest

from sdk import agentguild_refund_splits as split


def pin(s):
    return sha256(s.encode()).hexdigest()


def make(*weights, label="sample"):
    return split.Plan(pin(label), tuple((chr(65+i), x) for i, x in enumerate(weights)))


def event(head, label, amount=1):
    return split.Observation(head, pin("event-" + label), pin("proof-" + label), amount)


class Counts(unittest.TestCase):
    def test_fork(self):
        left, right = make(2, 1, 1), make(1, 2, 1)
        for plan, winner in ((left, 1), (right, 0)):
            a = split.prefix(plan, 1)
            self.assertEqual(tuple(w-x for w, x in zip(plan.weights, a)), (1, 1, 1))
            self.assertEqual(split.prefix(plan, 2)[winner] - a[winner], 1)
        self.assertEqual(split.prefix(make(1, 1, 1), 1), (1, 0, 0))

    def test_partial_reversal(self):
        plan = make(5, 3, 1)
        self.assertEqual(split.prefix(plan, 4), (3, 1, 0))
        self.assertEqual(split.prefix(plan, 5), (3, 2, 0))
        self.assertEqual(split.prefix(plan, 9), (5, 3, 1))

    def test_exhaustive_small(self):
        for w in product(range(5), repeat=4):
            if not sum(w):
                continue
            plan = make(*w)
            prev = (0,) * 4
            for t in range(1, sum(w)+1):
                a = split.prefix(plan, t)
                self.assertEqual(split._advance(w, t-1, prev, t), a)
                self.assertEqual(sum(a), t)
                for i in range(4):
                    self.assertTrue(prev[i] <= a[i] <= w[i])
                    self.assertLess(abs(a[i]*sum(w) - t*w[i]), sum(w))
                prev = a
            self.assertEqual(prev, w)

    def test_large_whole_periods(self):
        m = 10**15
        p = make(2*m, m, m, 0)
        self.assertEqual(split.prefix(p, 4*m-2), (2*m-1, m, m-1, 0))
        self.assertEqual(split.prefix(p, 4*m), p.weights)

    def test_stop_on_work_limit(self):
        with self.assertRaises(split.Hold):
            split.prefix(make(10**9, 1), 10**6)

    def test_invalid_terms(self):
        for entries in ((), [("A", 2)], (("A", True),), (("A", 0),), (("A", -1),),
                        (("A", 1), ("A", 2)), (("B", 3), ("A", 2)), ((" ", 1),),
                        (("A", 1 << 63),), (("A", 1.2),), (("A", 2, 3),),
                        tuple((f"a{i:02}", 1) for i in range(65))):
            with self.assertRaises(split.Hold):
                split.Plan(pin("s"), entries)
        for n in (True, 0.0, -1, 3):
            with self.assertRaises(split.Hold):
                split.prefix(make(2), n)


class Journal(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name)/"shared #1.db"
        split.initialize(self.file)
        self.plan = make(2, 1, 1)
        self.first = event(self.plan.root, "1")

    def save(self, row, plan=None):
        result = split.observe(self.file, plan or self.plan, row)
        self.assertFalse(result.authorizes_payment)
        return result

    def size(self):
        with closing(sqlite3.connect(self.file)) as con:
            return con.execute("SELECT count(*) FROM observations").fetchone()[0]

    def test_first_repeat_and_late_repeat(self):
        a = self.save(self.first)
        b = self.save(event(a.latest_head, "2"))
        old = self.save(self.first)
        self.assertEqual(old.disposition, "already_recorded")
        self.assertEqual(old.event_increment, (1, 0, 0))
        self.assertEqual(old.event_head, a.latest_head)
        self.assertEqual(b.event_increment, (0, 1, 0))
        self.assertEqual(old.latest_head, b.latest_head)
        self.assertEqual(old.latest_counts, (1, 1, 0))
        self.assertEqual(self.size(), 2)

    def test_reject_changed_plan_event_receipt_order_amount(self):
        a = self.save(self.first)
        other = make(1, 2, 1)
        for row in (replace(self.first, units=2), replace(self.first, receipt=pin("r")),
                    replace(self.first, prior=a.latest_head), event(a.latest_head, "big", 4),
                    event(self.plan.root, "stale"), event(pin("too soon"), "3"),
                    replace(self.first, prior=a.latest_head, event=pin("switched"))):
            with self.assertRaises(split.Hold):
                self.save(row)
        with self.assertRaises(split.Hold):
            self.save(event(a.latest_head, "b"), other)
        with self.assertRaises(split.Hold):
            self.save(replace(self.first, prior=other.root), other)
        self.assertEqual(self.size(), 1)

    def test_global_event_guard(self):
        self.save(self.first)
        other = make(2, 1, 1, label="other")
        with self.assertRaises(split.Hold):
            self.save(event(other.root, "1"), other)
        self.assertEqual(self.save(event(other.root, "2"), other).latest_counts, (1, 0, 0))

    def test_match_unequal_chunks(self):
        p = make(15, 9, 3)
        head = p.root
        total = 0
        for n in [4, 1, 12, 1, 9]:
            total += n
            r = self.save(event(head, str(total), n), p)
            self.assertEqual(r.latest_counts, split.prefix(p, total))
            head = r.latest_head

    def test_invalid_receipt(self):
        for field, value in (("units", False), ("units", 0), ("prior", pin("x").upper()),
                             ("receipt", None), ("event", "bad")):
            with self.assertRaises(split.Hold):
                replace(self.first, **{field: value})

    def test_storage_and_damage(self):
        with self.assertRaises(split.Hold):
            split.initialize(self.file)
        missing = self.file.with_suffix(".missing")
        with self.assertRaises(split.Hold):
            split.observe(missing, self.plan, self.first)
        self.assertFalse(missing.exists())
        self.save(self.first)
        with closing(sqlite3.connect(self.file)) as con:
            con.execute("UPDATE observations SET finish='[0,1,0]'")
            con.commit()
        with self.assertRaises(split.Hold):
            self.save(self.first)

    def test_eight_identical(self):
        barrier = threading.Barrier(8)
        def one(i):
            barrier.wait(timeout=20)
            return self.save(self.first)
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(one, range(8)))
        self.assertEqual(sum(r.disposition == "recorded" for r in results), 1)
        self.assertEqual({r.event_increment for r in results}, {(1, 0, 0)})
        self.assertEqual(self.size(), 1)

    def test_two_forks(self):
        barrier = threading.Barrier(2)
        def one(i):
            barrier.wait(timeout=20)
            try:
                return self.save(event(self.plan.root, str(i))).disposition
            except split.Hold:
                return "held"
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(one, range(2))), ["held", "recorded"])
        self.assertEqual(self.size(), 1)

    def test_killed_before_and_after_commit(self):
        for stage, size in (("before", 0), ("after", 1)):
            child = subprocess.run([sys.executable, str(Path(__file__).resolve()), stage,
                                    str(self.file)], cwd=Path(__file__).resolve().parents[2],
                                   env={**os.environ, "PYTHONPATH": "."}, timeout=25)
            self.assertEqual(child.returncode, 71)
            self.assertEqual(self.size(), size)
        self.assertEqual(self.save(self.first).disposition, "already_recorded")
        self.assertEqual(self.size(), 1)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] in ("before", "after"):
        original = sqlite3.connect

        class Interrupt(sqlite3.Connection):
            def commit(self):
                if sys.argv[1] == "after":
                    super().commit()
                os._exit(71)

        sqlite3.connect = lambda *a, **kw: original(*a, **kw, factory=Interrupt)
        case = make(2, 1, 1)
        split.observe(sys.argv[2], case, event(case.root, "1"))
        raise RuntimeError("simulated worker exit did not occur")
    unittest.main()
