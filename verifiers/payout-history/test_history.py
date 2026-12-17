"""Fictional revisions only. The tests have no payment or networking code."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import multiprocessing
import os
import sqlite3
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from overlap import experiment, revision, schedules, run
from agentguild_payout_history import Hold, PayoutHistory, Revision

FIVE = revision("a", 5)
SEVEN = revision("a", 7)
CLASH = Revision(SEVEN.origin, 7, "f" * 64)


def worker(path, pin, item, start, queue):
    start.wait(timeout=8)
    history = PayoutHistory(path, pin)
    try:
        history.remember_verified(item)
        queue.put("saved")
    except Hold:
        queue.put("held")


def stopped(path, pin):
    history = PayoutHistory(path, pin)
    history.remember_verified(SEVEN)
    with history.at_handoff(SEVEN):
        os._exit(34)  # Stop this throwaway child after persistence and before exit.


class Tests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "state.db"
        self.pin = PayoutHistory.create(self.path)
        self.history = PayoutHistory(self.path, self.pin)

    def handoff(self, item):
        with self.history.at_handoff(item):
            pass

    def test_missing_memory(self):
        self.assertIsNone(self.history.highest(FIVE.origin))
        self.assertRaises(Hold, self.handoff, FIVE)
        self.assertRaises(Hold, self.handoff, None)
        self.assertRaises(Hold, self.history.remember_verified, True)

    def test_repeat_and_restart(self):
        self.history.remember_verified(FIVE)
        self.history.remember_verified(FIVE)
        self.handoff(FIVE)
        again = PayoutHistory(self.path, self.pin)
        self.assertEqual(again.highest(FIVE.origin), 5)
        again.remember_verified(SEVEN)
        self.assertRaises(Hold, self.handoff, FIVE)
        self.assertRaises(Hold, self.history.remember_verified, FIVE)
        self.handoff(SEVEN)

    def test_clash_remains_on_rollback(self):
        self.history.remember_verified(SEVEN)
        self.assertRaises(Hold, self.handoff, CLASH)
        self.assertRaises(Hold, self.history.remember_verified, CLASH)
        self.assertRaises(Hold, self.handoff, SEVEN)
        self.assertRaises(Hold, self.handoff, CLASH)
        again = PayoutHistory(self.path, self.pin)
        self.assertRaises(Hold, again.highest, SEVEN.origin)
        self.assertRaises(Hold, again.remember_verified, revision("a", 8))
        again.remember_verified(revision("b", 8))
        self.assertEqual(again.highest("https://b.example"), 8)

    def test_tip_cannot_be_supplied_by_caller(self):
        self.history.remember_verified(FIVE)
        self.assertRaises(Hold, self.handoff, SEVEN)
        self.assertEqual(self.history.highest(FIVE.origin), 5)

    def test_wrong_or_lost_file(self):
        self.history.remember_verified(FIVE)
        other = self.path.with_name("other.db")
        wrong = PayoutHistory.create(other)
        self.assertRaises(Hold, PayoutHistory(other, self.pin).highest, FIVE.origin)
        self.assertRaises(Hold, PayoutHistory(self.path, wrong).remember_verified, SEVEN)
        self.assertRaises(Hold, PayoutHistory.create, self.path)
        self.handoff(FIVE)
        self.path.rename(self.path.with_name("moved.db"))
        self.assertRaises(Hold, self.history.highest, FIVE.origin)
        self.assertFalse(self.path.exists())

    def test_damaged_file(self):
        self.path.write_bytes(b"unreadable" * 100)
        self.assertRaises(Hold, self.history.highest, FIVE.origin)
        self.assertRaises(Hold, self.history.remember_verified, FIVE)
        self.assertRaises(Hold, self.handoff, FIVE)

    def test_bad_flag(self):
        self.history.remember_verified(FIVE)
        db = sqlite3.connect(self.path)
        with db:
            db.execute("UPDATE latest SET clash=2")
        db.close()
        self.assertRaises(Hold, self.handoff, FIVE)

    def test_boundaries(self):
        for v in (0, 2**53-1):
            self.history.remember_verified(revision("a", v))
            self.assertEqual(self.history.highest(FIVE.origin), v)
        for v in (-1, False, 2**53, 3.0, "5", None):
            self.assertRaises(Hold, Revision, FIVE.origin, v, FIVE.digest)
        for v in ("", "a"*65, "Z"*64, "a"*64+"\n", b"1"*64):
            self.assertRaises(Hold, Revision, FIVE.origin, 4, v)
            self.assertRaises(Hold, PayoutHistory, self.path, v)

    def test_origin_key(self):
        self.history.remember_verified(SEVEN)
        host = "https://a.example"
        for origin in (None, "https://a.EXAMPLE", "http://a.example", "https://user@a.example",
                       "https://a.example.com:0", "https://127.0.0.1", "https://xn--a.example",
                       "https://a..example", "https://a.%65xample", "https://_test.example",
                       host+"/", host+"?", host+".", host+"\\path", host+"#x", host+":",
                       host+":443", host+":65536", host+":080", host+" ", host+"\n"):
            self.assertRaises(Hold, self.history.highest, origin)
        alternate = Revision(host+":8443", 4, "4"*64)
        self.history.remember_verified(alternate)
        self.assertEqual(self.history.highest(host), 7)
        self.assertEqual(self.history.highest(alternate.origin), 4)

    def test_worker_error_releases_lock(self):
        self.history.remember_verified(FIVE)
        with self.assertRaises(ArithmeticError):
            with self.history.at_handoff(FIVE):
                raise ArithmeticError
        self.history.remember_verified(SEVEN)
        self.handoff(SEVEN)

    def test_writer_waits_or_holds(self):
        self.history.remember_verified(FIVE)
        other = PayoutHistory(self.path, self.pin)
        with self.history.at_handoff(FIVE):
            self.assertRaises(Hold, other.remember_verified, SEVEN)
        self.handoff(FIVE)
        other.remember_verified(SEVEN)
        self.assertRaises(Hold, self.handoff, FIVE)

    def test_crash_after_durable_observation(self):
        self.history.remember_verified(FIVE)
        proc = multiprocessing.get_context("spawn").Process(target=stopped, args=(self.path, self.pin))
        proc.start()
        proc.join(10)
        self.assertEqual(proc.exitcode, 34)
        proc.close()
        self.assertRaises(Hold, self.handoff, FIVE)
        self.handoff(SEVEN)

    def test_replicas_converge(self):
        ctx = multiprocessing.get_context("spawn")
        start, queue = ctx.Event(), ctx.Queue()
        children = [ctx.Process(target=worker, args=(self.path, self.pin, revision("a", n), start, queue))
                    for n in (5, 7, 2, 4, 3, 6, 1, 0)]
        for child in children:
            child.start()
        start.set()
        rows = [queue.get(timeout=10) for _ in children]
        for child in children:
            child.join(10)
            self.assertEqual(child.exitcode, 0)
            child.close()
        queue.close()
        self.assertIn("saved", rows)
        self.handoff(SEVEN)
        self.assertRaises(Hold, self.handoff, FIVE)

    def test_specific_overlap(self):
        challenge = json.loads(Path(__file__).with_name("challenge.json").read_bytes())
        self.assertEqual(challenge["authorized_actions"], [])
        self.assertEqual(challenge["seller"], FIVE.origin)
        self.assertEqual(challenge["orders"], ["VPCvpHch", "VPCvHpch"])
        for i, order in enumerate(challenge["orders"]):
            path = self.path.with_name(f"run-{i}.db")
            pin = PayoutHistory.create(path)
            old, new = PayoutHistory(path, pin), PayoutHistory(path, pin)
            old.remember_verified(revision("a", challenge["initial_sequence"]))
            self.assertEqual(run(old, new, order, FIVE, SEVEN), (i == 0, False))
            self.assertEqual(old.highest(SEVEN.origin), 7)

    def test_later_observation_invalidates_first_comparison(self):
        # No reusable ticket survives the first block.
        self.history.remember_verified(FIVE)
        self.handoff(FIVE)
        PayoutHistory(self.path, self.pin).remember_verified(SEVEN)
        self.assertRaises(Hold, self.handoff, FIVE)

    def test_all_schedules(self):
        self.assertEqual(len(set(schedules())), 70)
        seen = experiment()
        self.assertEqual(seen["authorized_actions"], [])
        self.assertEqual(set(seen["results"]), {"rotated", "same_revision", "different_payer", "different_origin"})
        for name, row in seen["results"].items():
            self.assertEqual(row["schedules"], 70)
            self.assertEqual(row["current_lost_in_history"], 0)
            self.assertEqual(list(row["superseded_at_handoff"].values()),
                             [65, 50, 30, 12, 0] if name == "rotated" else [0]*5)


if __name__ == "__main__":
    unittest.main()
