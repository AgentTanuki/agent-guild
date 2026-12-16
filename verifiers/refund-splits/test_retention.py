"""Entirely fictional local journals. No contact with a service, payment or wallet."""
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from sdk.agentguild_retained_ack import (
    Archive, Inclusion, Snapshot, capture, review, _root, _siblings, _reconstruct, _leaf,
)
from sdk.agentguild_refund_witness import Request, advance, authenticate, initialize
from test_witness import Hold, contract, items, pin


def reference_root(rows):
    # Independent, iterative adjacent pairing, promote an odd last node unchanged.
    level = [sha256(bytes([0]) + bytes.fromhex(row)).digest() for row in rows]
    while len(level) > 1:
        pairs = [sha256(bytes([1]) + a + b).digest() for a, b in zip(level[::2], level[1::2])]
        level = pairs + (level[-1:] if len(level) % 2 else [])
    return level[0]


class Structure(unittest.TestCase):
    def test_iterative_roots_and_all_positions(self):
        rows = tuple(pin("receipt" + str(i)) for i in range(256))
        count = 0
        for size in range(1, 257):
            cut = rows[:size]
            root = reference_root(cut)
            self.assertEqual(_root(cut), root)
            # Build the complete set of sibling paths once per size.
            nodes = [sha256(b"\x00" + bytes.fromhex(x)).digest() for x in cut]
            paths = [[] for _ in cut]
            width = 1
            while len(nodes) > 1:
                for index in range(size):
                    other = index // width ^ 1
                    if other < len(nodes):
                        paths[index].append(nodes[other].hex())
                level = [sha256(b"\x01"+a+b).digest() for a, b in zip(nodes[::2], nodes[1::2])]
                nodes = level + (nodes[-1:] if len(nodes) % 2 else [])
                width *= 2
            for i, path in enumerate(paths):
                proof = Inclusion(i, tuple(path))
                self.assertEqual(_reconstruct(_leaf(cut[i]), i, size, proof.siblings), root)
                count += 1
            for i in {0, size // 2, size - 1}:
                self.assertEqual(_siblings(cut, i), tuple(paths[i]))
        self.assertEqual(count, 32896)

    def test_shape_and_bounds(self):
        h = pin("a")
        for bad in (-1, True, 256, 1.0):
            with self.assertRaises(Hold):
                Inclusion(bad, ())
        for bad in ("", [], (h,) * 9, (h.upper(),), (1,), (b"a",)):
            with self.assertRaises(Hold):
                Inclusion(0, bad)
        for bad in (0, -1, True, 257, 1.0):
            with self.assertRaises(Hold):
                Snapshot(h, h, bad, h)


class Retention(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "owner.db"
        self.reg = contract()
        self.keys = {pin("one"): b"a"*32, pin("two"): b"b"*32}
        self.rows = items(self.reg, (1, 1, 2, 1))
        initialize(self.path, self.reg)
        head = self.reg.empty
        self.accepted = []
        for i, n in enumerate((2, 3, 4)):
            request = Request(pin("two" if i == 2 else "one"), pin(str(i)), head, self.rows[:n])
            if i == 1:
                self.early = capture(self.path, self.reg)
            response = self.accept(request)
            self.accepted.append((request, response))
            head = response.current_head
        self.archive = capture(self.path, self.reg)
        self.snapshot = self.archive.snapshot
        self.pin = self.snapshot.commitment
        self.original, self.response = self.accepted[1]
        self.proof = self.archive.prove(self.reg, self.original)

    def accept(self, request):
        tag = authenticate(self.reg, request, self.keys[request.writer])
        return advance(self.path, self.reg, request, tag, keys=self.keys)

    def inspect(self, request, proof, **changes):
        kw = dict(trusted_commitment=self.pin, now_ms=101, cache_end_ms=100)
        kw.update(changes)
        r = review(self.reg, request, self.snapshot, proof, **kw)
        self.assertIs(r.authorizes_payment, False)
        self.assertIs(r.authorizes_retry, False)
        return r

    def test_three_times_and_unknown_deadline(self):
        for deadline, time, window in ((100, 99, "before_limit"), (100, 100, "at_or_after_limit"),
                                       (100, 101, "at_or_after_limit"), (None, 101, "unknown")):
            for q, resp in self.accepted:
                p = self.archive.prove(self.reg, q)
                r = self.inspect(q, p, now_ms=time, cache_end_ms=deadline)
                self.assertEqual((r.state, r.receipt), ("accepted_in_snapshot", resp.receipt))
                self.assertEqual(r.cache_window, window)
                missing = self.inspect(q, None, now_ms=time, cache_end_ms=deadline)
                self.assertEqual((missing.state, missing.receipt), ("unknown", None))
                self.assertEqual(missing.cache_window, window)

    def test_identical_history_different_submission(self):
        q = self.original
        for variant in (replace(q, nonce=pin("other")), replace(q, writer=pin("two")),
                        replace(q, expected_head=self.reg.empty), replace(q, history=self.rows),
                        replace(q, history=items(self.reg, (1, 1, 1)))):
            self.assertIsNone(self.archive.prove(self.reg, variant))
            self.assertEqual(self.inspect(variant, None).state, "unknown")
            with self.assertRaises(Hold):
                self.inspect(variant, self.proof)

    def test_checkpoint_before_commit(self):
        p = self.early.prove(self.reg, self.original)
        self.assertIsNone(p)
        r = review(self.reg, self.original, self.early.snapshot, p,
                   trusted_commitment=self.early.snapshot.commitment, now_ms=200)
        self.assertEqual((r.state, r.authorizes_retry, r.authorizes_payment), ("unknown", False, False))
        self.assertEqual(self.inspect(self.original, self.proof).receipt, self.response.receipt)

    def test_archive_survives_without_journal(self):
        copy = self.path.read_bytes()
        self.assertEqual(capture(self.path, self.reg), self.archive)
        self.assertEqual(copy, self.path.read_bytes())
        self.path.rename(self.path.with_suffix(".offline"))
        with self.assertRaises(Hold):
            capture(self.path, self.reg)
        self.assertFalse(self.path.exists())
        self.assertNotEqual(self.snapshot.head, self.response.receipt)
        self.assertEqual(self.inspect(self.original, self.proof).receipt, self.response.receipt)
        self.assertFalse(self.path.exists())

    def test_partial_owner_data_loss(self):
        with closing(sqlite3.connect(self.path)) as db:
            with db:
                db.execute("DELETE FROM accepted WHERE cutoff=12")
        with self.assertRaises(Hold):
            capture(self.path, self.reg)
        self.assertEqual(self.inspect(self.original, self.proof).state, "accepted_in_snapshot")

    def test_archive_and_scope(self):
        h, s = pin("other"), self.snapshot
        with self.assertRaises(Hold):
            self.inspect(self.original, self.proof, trusted_commitment=h)
        for alt in (replace(s, scope=h), replace(s, head=h), replace(s, root=h), replace(s, size=s.size+1)):
            with self.assertRaises(Hold):
                review(self.reg, self.original, alt, self.proof, trusted_commitment=self.pin, now_ms=101)
        with self.assertRaises(Hold):
            self.archive.prove(replace(self.reg, instance=h), self.original)
        for rows in (self.archive.entries[:-1], self.archive.entries[::-1],
                     (self.archive.entries[0],)*3, (h,)+self.archive.entries[1:]):
            with self.assertRaises(Hold):
                Archive(s, rows)

    def test_proof_length_direction_and_nodes(self):
        p = self.proof
        for idx in (0, 2, 3):
            with self.assertRaises(Hold):
                self.inspect(self.original, replace(p, index=idx))
        for nodes in ((), p.siblings[1:], p.siblings + (pin("more"),), p.siblings[::-1],
                      (pin("other"),) + p.siblings[1:]):
            with self.assertRaises(Hold):
                self.inspect(self.original, Inclusion(p.index, nodes))

    def test_times_and_no_receipts(self):
        for invalid in (-1, True, "100", 2**63, 101.5):
            with self.assertRaises(Hold):
                self.inspect(self.original, self.proof, now_ms=invalid)
            with self.assertRaises(Hold):
                self.inspect(self.original, self.proof, cache_end_ms=invalid)
        empty = self.path.with_name("nothing.db")
        initialize(empty, self.reg)
        with self.assertRaises(Hold):
            capture(empty, self.reg)
