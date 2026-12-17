"""Offline checks for a single trusted local journal."""
from hashlib import sha256
from itertools import product
import os
import subprocess
import time
from threading import Barrier
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
import agentguild_source_queue as queue
sys.path.pop(0)

START = 2_000_000_000
STEP = 8 * 3600
END = START + 3 * STEP
JOB = b"fictional source / original-order-17"
ROUTE = b'["public","GET","https://example.invalid/jobs/17","no-body"]'
POLICY = dict(free_read_only=True, payment_disabled=True, redirects_disabled=True)
OUTAGE = dict(outcome="source_unavailable", evidence=b"HTTP 503 / temporary outage")


class SourceTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "watch db #1"
        self.pin = queue.SourceQueue.create(self.path)
        self.q = self.reopen()
        self.now = START * 10**9
        self.addCleanup(setattr, queue, "time", queue.time)
        queue.time = SimpleNamespace(time_ns=lambda: self.now)
        self.q.register(JOB, ROUTE, stop_before=END + 3600)

    def reopen(self):
        return queue.SourceQueue(self.path, self.pin)

    def reserve(self, **kwargs):
        return self.reopen().reserve(JOB, ROUTE, **{**POLICY, **kwargs})

    def read(self):
        r = self.reopen().inspect(JOB, ROUTE)
        self.assertFalse(r["authorizes_work"] or r["authorizes_payment"])
        self.assertEqual(r["job_status"], "unknown")
        self.assertEqual(r["cutoff_ns"], END * 10**9)
        self.assertEqual(r["route_sha256"], sha256(ROUTE).hexdigest())
        return r

    def finish(self, ticket, **kwargs):
        self.reopen().finish(JOB, ROUTE, ticket, **{**OUTAGE, **kwargs})

    def test_initial(self):
        r = self.read()
        self.assertEqual(r["next_check_at"], START)
        self.assertEqual(r["state"], "not_checked")
        self.assertEqual(r["history"], [])
        if os.name != "nt":
            self.assertEqual(os.stat(self.path).st_mode & 0o077, 0)

    def test_database_identity(self):
        with self.assertRaises(FileExistsError):
            queue.SourceQueue.create(self.path)
        new = self.path.with_suffix(".tmp")
        with self.assertRaises(queue.Hold):
            queue.SourceQueue(new, self.pin).inspect(JOB, ROUTE)
        self.assertFalse(new.exists())
        other = queue.SourceQueue.create(new)
        with self.assertRaises(queue.Hold):
            queue.SourceQueue(self.path, other).inspect(JOB, ROUTE)

    def test_rebinding(self):
        self.reserve()
        for route in (ROUTE, ROUTE + b"!"):
            with self.assertRaises(queue.Hold):
                self.q.register(JOB, route, stop_before=END + 1)
        for j, r in ((b"job2", ROUTE), (JOB, ROUTE + b"!")):
            with self.assertRaises(queue.Hold):
                self.q.reserve(j, r, **POLICY)
        self.assertEqual(self.read()["checks_used"], 1)

    def test_strict_flags(self):
        for flags in product((False, True, 1, None), repeat=3):
            if all(v is True for v in flags):
                continue
            with self.assertRaises(queue.Hold):
                self.reserve(**dict(zip(POLICY, flags)))
        self.assertEqual(self.read()["checks_used"], 0)

    def test_stop_before(self):
        for end in (True, START, START - 1, END + 0.5, 2**33):
            with self.assertRaises(queue.Hold):
                self.q.register(b"other", ROUTE, stop_before=end)
        self.q.register(b"other", ROUTE, stop_before=START + STEP)
        ticket = self.q.reserve(b"other", ROUTE, **POLICY)
        self.q.finish(b"other", ROUTE, ticket, **OUTAGE)
        self.assertEqual(self.q.inspect(b"other", ROUTE)["state"], "stale_unchecked")
        self.assertEqual(self.read()["state"], "not_checked")

    def test_lost_ticket(self):
        self.reserve()
        for t in (START + STEP, END, END + STEP):
            self.now = t * 10**9
            self.assertEqual(self.read()["state"], "in_flight")
            with self.assertRaises(queue.Hold):
                self.reserve()
        self.assertEqual(self.read()["checks_used"], 1)

    def test_wrong_and_used_token(self):
        ticket = self.reserve()
        with self.assertRaises(queue.Hold):
            self.finish(b"wrong")
        self.assertEqual(self.read()["state"], "in_flight")
        self.finish(ticket)
        with self.assertRaises(queue.Hold):
            self.finish(ticket)
        self.now += STEP * 10**9
        other = self.reserve()
        with self.assertRaises(queue.Hold):
            self.finish(ticket)
        self.finish(other)
        self.assertEqual(self.read()["checks_used"], 2)

    def test_late_outage(self):
        ticket = self.reserve()
        self.now = END * 10**9
        self.finish(ticket)
        self.assertEqual(self.read()["state"], "stale_unchecked")
        self.assertIsNone(self.read()["next_check_at"])

    def test_day_expires(self):
        self.now = END * 10**9
        with self.assertRaises(queue.Hold):
            self.reserve()
        self.assertEqual(self.read()["state"], "stale_unchecked")
        self.assertEqual(self.read()["history"], [])

    def test_clock_reversal(self):
        self.now += 12
        self.read()
        self.now -= 1
        with self.assertRaises(queue.Hold):
            self.reserve()
        self.now += 1
        self.assertEqual(self.read()["checks_used"], 0)

    def test_malformed_result(self):
        ticket = self.reserve()
        for value in (True, None, 1.0, -1, 2**32):
            with self.assertRaises(queue.Hold):
                self.finish(ticket, retry_after=value)
        for value in ("", "expired", 0, False, ["stop"], None):
            with self.assertRaises(queue.Hold):
                self.finish(ticket, outcome=value)
        for value in (None, b"", b"x" * 65537, "read"):
            with self.assertRaises(queue.Hold):
                self.finish(ticket, evidence=value)
        with self.assertRaises(queue.Hold):
            self.finish(ticket, outcome="stop", retry_after=1)
        self.assertEqual(self.read()["state"], "in_flight")

    def test_finish_time_and_later_retry(self):
        ticket = self.reserve()
        self.now += 7_000_000_001
        self.finish(ticket, retry_after=STEP + 31)
        self.assertEqual(self.read()["next_check_at"], START + STEP + 39)
        self.now += (STEP + 31) * 10**9 - 1
        with self.assertRaises(queue.Hold):
            self.reserve()
        self.now += 1
        self.reserve()

    def test_maximum_delay(self):
        self.finish(self.reserve(), retry_after=2**32 - 1)
        self.assertEqual(self.read()["state"], "stale_unchecked")

    def test_three_identical_failures(self):
        for n in range(1, 4):
            self.finish(self.reserve())
            r = self.read()
            self.assertEqual(r["checks_used"], n)
            self.assertEqual(r["state"], "source_unavailable" if n < 3 else "stale_unchecked")
            if n < 3:
                self.now += STEP * 10**9
        self.assertEqual(len({x["evidence_sha256"] for x in r["history"]}), 1)
        self.assertIsNone(r["next_check_at"])
        with self.assertRaises(queue.Hold):
            self.reserve()
        self.assertNotIn(OUTAGE["evidence"], self.path.read_bytes())
        self.assertNotIn(ROUTE, self.path.read_bytes())

    def test_stop_on_evidence(self):
        self.finish(self.reserve())
        self.now += STEP * 10**9
        self.finish(self.reserve(), outcome="response_received", evidence=b"200")
        self.assertEqual(self.read()["state"], "response_received")
        self.assertIsNone(self.read()["next_check_at"])
        self.now += STEP * 10**9
        with self.assertRaises(queue.Hold):
            self.reserve()

    def test_explicit_stop(self):
        self.finish(self.reserve(), outcome="stop", evidence=b"402")
        self.assertEqual(self.read()["state"], "stop")
        self.assertIsNone(self.read()["next_check_at"])

    def test_denied_read_retains_cutoff(self):
        self.now = END * 10**9
        with self.assertRaises(queue.Hold):
            self.reserve()
        self.now -= 1
        with self.assertRaises(queue.Hold):
            self.reserve()
        self.now += 1
        self.assertEqual(self.read()["checks_used"], 0)

    def test_no_rounding_past_end(self):
        self.now += 12
        self.q.register(b"other", ROUTE, stop_before=START + STEP + 1)
        ticket = self.q.reserve(b"other", ROUTE, **POLICY)
        self.q.finish(b"other", ROUTE, ticket, **OUTAGE)
        self.assertIsNone(self.q.inspect(b"other", ROUTE)["next_check_at"])

    def interrupt(self, point):
        marker = self.path.with_suffix(".ready")
        args = [sys.executable, "-IB", str(Path(__file__).resolve()), "--child",
                str(self.path), self.pin, point]
        with subprocess.Popen(args, stdin=subprocess.DEVNULL) as child:
            try:
                end = time.monotonic() + 20
                while not marker.exists() and child.poll() is None and time.monotonic() < end:
                    time.sleep(.02)
                self.assertTrue(marker.exists())
                self.assertIsNone(child.poll())
            finally:
                if child.poll() is None:
                    child.kill()
                self.assertNotEqual(child.wait(timeout=10), 0)

    def test_process_lost_after_reservation(self):
        self.interrupt("reserved")
        self.now += STEP * 10**9
        with self.assertRaises(queue.Hold):
            self.reserve()
        r = self.read()
        self.assertEqual((r["checks_used"], r["state"]), (1, "in_flight"))
        self.assertIsNone(r["history"][0]["finished_ns"])

    def test_process_lost_after_outage_commit(self):
        self.interrupt("finished")
        with self.assertRaises(queue.Hold):
            self.reserve()
        self.now += STEP * 10**9
        self.finish(self.reserve(), outcome="stop")
        r = self.read()
        self.assertEqual([x["outcome"] for x in r["history"]], ["source_unavailable", "stop"])

    def test_concurrent_consumption(self):
        ready = Barrier(8)

        def attempt(_):
            ready.wait(timeout=20)
            try:
                return self.reserve()
            except queue.Hold:
                return None

        with ThreadPoolExecutor(max_workers=8) as pool:
            tickets = [v for v in pool.map(attempt, range(8)) if v]
            self.assertEqual(len(tickets), 1)
            ready = Barrier(8)

            def close(_):
                ready.wait(timeout=20)
                try:
                    self.finish(tickets[0])
                    return True
                except queue.Hold:
                    return False

            self.assertEqual(sum(pool.map(close, range(8))), 1)
        self.assertEqual(self.read()["checks_used"], 1)


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "--child":
        path, pin, point = sys.argv[2:]
        queue.time = SimpleNamespace(time_ns=lambda: START * 10**9)
        q = queue.SourceQueue(path, pin)
        ticket = q.reserve(JOB, ROUTE, **POLICY)
        if point == "finished":
            q.finish(JOB, ROUTE, ticket, **OUTAGE)
        Path(path).with_suffix(".ready").touch(exist_ok=False)
        time.sleep(30)
    else:
        unittest.main()
