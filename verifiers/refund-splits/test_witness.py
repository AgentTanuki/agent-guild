"""Independent SQLite witness with disposable keys and fictional transfers."""
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
import multiprocessing
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from sdk.agentguild_refund_sequence import (
    Delivery, Hold, Plan, Stream, deliver, initialize_ordered, recorded,
)
from sdk.agentguild_refund_witness import (
    Register, Request, advance, authenticate, initialize, recover,
)


def pin(text):
    return sha256(text.encode("ascii")).hexdigest()


def contract(weights=(4, 2, 2)):
    stream = Stream(Plan(pin("job"), tuple(zip("ABC", weights))), pin("issuer"), 10, "contiguous")
    return Register(stream, pin("allocation v1"), pin("external witness"))


def items(reg, units):
    return tuple(Delivery(reg.stream.root, n, pin("id"+str(n)), pin(f"event {n} {value}"), value)
                 for n, value in enumerate(units, 10))


def worker(path, reg, proposal, tag, keys, ready=None, output=None):
    if ready is not None:
        ready.wait(timeout=30)
    try:
        result = advance(path, reg, proposal, tag, keys=keys)
    except Hold as error:
        if output is None:
            raise
        output.put(str(error))
        return
    if output is None:
        # The process exits immediately after commit. It sends no receipt back.
        os._exit(27)
    output.put(result.state)


def interrupted(path, register, proposal, tag, keys):
    # Exit as soon as the guard, rows and receipt are staged, before COMMIT.
    import sdk.agentguild_refund_witness as w
    from contextlib import contextmanager
    original = w._transaction

    @contextmanager
    def cut(p):
        with original(p) as db:
            yield db
            os._exit(29)

    w._transaction = cut
    w.advance(path, register, proposal, tag, keys=keys)


class Witness(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "authority.db"
        self.reg = contract()
        self.a = items(self.reg, (1, 1, 2, 1))
        self.b = items(self.reg, (2, 1, 1, 1))
        self.keys = {pin(str(i)): os.urandom(32) for i in range(8)}
        initialize(self.path, self.reg)

    def proposal(self, history, head=None, worker=0, name="proposal"):
        return Request(pin(str(worker)), pin(name), head or self.reg.empty, history)

    def tag(self, q):
        return authenticate(self.reg, q, self.keys[q.writer])

    def check(self, q, state, operation=recover):
        r = operation(self.path, self.reg, q, self.tag(q), keys=self.keys)
        self.assertEqual(r.state, state)
        self.assertIs(r.authorizes_payment, False)
        self.assertIs(r.authorizes_retry, False)
        self.assertEqual(r.receipt is not None, state in ("accepted", "already_accepted", "ack_recovered"))
        return r

    def accept(self, q):
        return self.check(q, "accepted", advance).current_head

    def hold(self, q, reason, operation=advance):
        with self.assertRaisesRegex(Hold, reason):
            operation(self.path, self.reg, q, self.tag(q), keys=self.keys)

    def test_extension_checks_both_inputs(self):
        self.assertEqual(self.a[1], self.b[1])
        h = self.accept(self.proposal(self.a[:2], name="11"))
        fork = self.proposal(self.b[:3], h)
        self.hold(fork, "history fork")
        self.check(fork, "conflicting_history")
        self.hold(self.proposal(self.a[:2], h), "no extension")
        self.hold(self.proposal(self.a[:1], h), "no extension")
        h2 = self.accept(self.proposal(self.a[:3], h))
        self.hold(self.proposal(self.a, h, worker=1), "stale writer")
        self.accept(self.proposal(self.a, h2, worker=1))

    def test_two_journals_same_totals_different_history(self):
        reg = contract((2, 1, 1))
        cuts = []
        for i, values in enumerate(((1, 1, 2), (2, 1, 1))):
            file = self.path.parent / str(i)
            initialize_ordered(file, reg.stream)
            rows = items(reg, values)
            for item in rows:
                result = deliver(file, reg.stream, item)
            self.assertEqual(result.totals, (2, 1, 1))
            cuts.append(recorded(file, reg.stream, rows[1]).increment)
        self.assertEqual(cuts, [(0, 1, 0), (1, 0, 0)])

    def test_same_final_history_three_outcomes(self):
        first = self.proposal(self.a[:2], name="11")
        h = self.accept(first)
        query = self.proposal(self.a[:3], h)
        self.check(query, "no_receipt_yet")
        final = []
        for n, result in enumerate(("ack_recovered", "prefix_only", "checkpoint_by_other_request")):
            self.path = self.path.parent / f"w{n}"
            initialize(self.path, self.reg)
            self.assertEqual(self.accept(first), h)
            last = h
            if n != 1:
                last = self.accept(replace(query, writer=pin(str(n))))
            receipt = self.accept(self.proposal(self.a, last, name="13"))
            final.append(receipt)
            before = self.path.read_bytes()
            got = self.check(query, result)
            self.assertEqual(got.current_head, receipt)
            self.assertEqual(got.receipt, last if n == 0 else None)
            self.assertEqual(before, self.path.read_bytes())
        self.assertEqual(len(set(final)), 3)

    def test_worker_dies_after_commit(self):
        h = self.accept(self.proposal(self.a[:2], name="11"))
        q = self.proposal(self.a[:3], h)
        self.crash(worker, q, 27)
        # Another writer observes its own request was not the committed one.
        other = replace(q, writer=pin("1"))
        current = self.check(other, "checkpoint_by_other_request").current_head
        latest = self.accept(self.proposal(self.a, current, worker=1, name="13"))
        r = self.check(q, "ack_recovered")
        self.assertEqual((r.receipt, r.current_head), (current, latest))
        before = self.path.read_bytes()
        self.assertEqual(self.check(q, "already_accepted", advance).receipt, r.receipt)
        self.assertEqual(self.path.read_bytes(), before)

    def crash(self, target, q, code):
        ctx = multiprocessing.get_context("spawn")
        child = ctx.Process(target=target, args=(self.path, self.reg, q, self.tag(q), self.keys))
        child.start()
        child.join(30)
        if child.is_alive():
            child.terminate()
            child.join()
            self.fail("worker timeout")
        self.assertEqual(child.exitcode, code)

    def test_worker_dies_before_commit(self):
        h = self.accept(self.proposal(self.a[:2], name="11"))
        q = self.proposal(self.a[:3], h)
        self.crash(interrupted, q, 29)
        self.assertEqual(self.check(q, "no_receipt_yet").current_head, h)
        self.accept(self.proposal(self.a, h, worker=1))
        self.check(q, "prefix_only")

    def test_eight_process_race(self):
        ctx = multiprocessing.get_context("spawn")
        qs = [self.proposal((self.a, self.b)[n % 2][:3], worker=n) for n in range(8)]
        ready, results = ctx.Barrier(len(qs)), ctx.Queue()
        children = [ctx.Process(target=worker, args=(self.path, self.reg, q, self.tag(q),
                                                    self.keys, ready, results)) for q in qs]
        for child in children:
            child.start()
        try:
            votes = [results.get(timeout=35) for _ in children]
            self.assertEqual(sorted(votes), ["accepted"]+["stale writer"]*7)
            replies = [recover(self.path, self.reg, q, self.tag(q), keys=self.keys) for q in qs]
            self.assertEqual(len({r.current_head for r in replies}), 1)
            self.assertEqual(sorted(r.state for r in replies), ["ack_recovered"] +
                             ["checkpoint_by_other_request"]*3 + ["conflicting_history"]*4)
        finally:
            for child in children:
                child.join(3)
                if child.is_alive():
                    child.terminate()
                    child.join()
            results.close()
            results.join_thread()
        self.assertEqual([c.exitcode for c in children], [0]*8)

    def test_nonce_reuse(self):
        q = self.proposal(self.a[:3])
        h = self.accept(q)
        for changed in (replace(q, history=self.b[:3]), replace(q, expected_head=h),
                        replace(q, history=self.a)):
            for op in (recover, advance):
                self.hold(changed, "nonce reused", op)
        self.check(q, "ack_recovered")

    def test_scope_and_authentication(self):
        q = self.proposal(self.a[:3])
        tag = self.tag(q)
        for other in (replace(q, writer=pin("1")), replace(q, nonce=pin("new")),
                      replace(q, history=self.b[:3]), replace(q, expected_head=pin("old"))):
            for op in (advance, recover):
                with self.assertRaisesRegex(Hold, "bad request"):
                    op(self.path, self.reg, other, tag, keys=self.keys)
        for reg in (replace(self.reg, instance=pin("elsewhere")), replace(self.reg, rule=pin("v2"))):
            with self.assertRaisesRegex(Hold, "bad request"):
                advance(self.path, reg, q, tag, keys=self.keys)
            with self.assertRaisesRegex(Hold, "wrong witness"):
                recover(self.path, reg, q, authenticate(reg, q, self.keys[q.writer]), keys=self.keys)
        with self.assertRaisesRegex(Hold, "unauthorized"):
            recover(self.path, self.reg, q, tag, keys={})
        for bad in (None, "", b"", os.urandom(32)):
            with self.assertRaises(Hold):
                advance(self.path, self.reg, q, bad, keys=self.keys)
        self.check(q, "no_receipt_yet")

    def test_invalid_inputs(self):
        a, b, c, d = self.a
        for rows in ((), self.a*65, [a], (a, c), (b, a), (a, replace(b, event=a.event)),
                     (a, replace(b, receipt=a.receipt)), (a, replace(b, units=8)),
                     (replace(a, stream=pin("other")),), (None,)):
            with self.assertRaises(Hold):
                self.tag(self.proposal(rows))

    def test_corruption_and_missing_file(self):
        q = self.proposal(self.a[:3])
        self.accept(q)
        self.assertRaises(Hold, initialize, self.path, self.reg)
        snapshot = self.path.read_bytes()
        for change in ("DELETE FROM prefix WHERE seq=11", "DELETE FROM accepted",
                       "UPDATE prefix SET digest=lower(hex(zeroblob(32))) WHERE seq=10",
                       "UPDATE guard SET head='old'", "UPDATE accepted SET writer='bad'",
                       "CREATE TRIGGER altered AFTER UPDATE ON guard BEGIN SELECT 1; END"):
            self.path.write_bytes(snapshot)
            with closing(sqlite3.connect(self.path)) as db:
                db.execute(change)
                db.commit()
            for op in (advance, recover):
                with self.assertRaises(Hold):
                    op(self.path, self.reg, q, self.tag(q), keys=self.keys)
        self.path = self.path.parent / "absent"
        for op in (advance, recover):
            self.hold(q, "witness unavailable", op)
            self.assertFalse(self.path.exists())
