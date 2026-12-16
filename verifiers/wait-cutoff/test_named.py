"""Positive cases, ambiguous clocks and damaged or substituted handoffs."""
from contextlib import ExitStack
from dataclasses import replace
from itertools import permutations
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from named import (NS, START, ORDER, POLICY, schedule, status, digest, run)


class Clocks(TestCase):
    def setUp(self):
        ctx = ExitStack()
        self.addCleanup(ctx.close)
        self.path = Path(ctx.enter_context(TemporaryDirectory())) / "status.db"
        self.now = START*NS
        ctx.enter_context(patch.object(status, "_now", lambda: self.now))
        ident = status.StatusJournal.create(self.path)
        self.journal = status.StatusJournal(self.path, ident)
        self.b = schedule(self.journal, b"B", 15)
        self.pin = self.b.pin()
        self.journal.watch(*ORDER, max_reads=1, min_interval=1, deadline=START+60)
        self.ticket = self.journal.claim(*ORDER, **POLICY)

    def observed(self, error=0, **kw):
        params = dict(observer=self.b.observer, clock=self.b.clock,
                      pin=self.pin, max_error_ns=error)
        params.update(kw)
        j = status.StatusJournal(self.path, self.journal.identity)
        return self.b.observe(j, *ORDER, **params)

    def assess(self, raw, *others, pinned=None, plan=None):
        result = (plan or self.b).assess([raw, *others], pin=self.pin,
                                         sighting_pin=digest(raw) if pinned is None else pinned)
        self.assertEqual(result["authorized_actions"], [])
        self.assertEqual(result["in_time"], result["timing"] == "before_cutoff")
        return result["timing"]

    def verified(self):
        self.journal.record(*ORDER, self.ticket, outcome="verified_result")

    def test_demo(self):
        self.assertEqual(run(), dict(
            written_14_B_sees_15_exact="at_or_after_cutoff", B_sees_14_error_1="overlaps_cutoff",
            B_sees_14_error_under_1="before_cutoff", B_sees_16_error_1="at_or_after_cutoff",
            B_unknown_error="unknown_clock_error", B_two_copies_differ="conflicting_copies",
            C_sees_15_error_1="before_cutoff", reservations=1, calls_sent=0, authorized_actions=[]))

    def test_resolution_sweep(self):
        self.verified()
        for delta in (-NS-1, -NS, -NS+1, -1, 0, 1, NS-1, NS, NS+1):
            self.now = (START+15)*NS+delta
            for radius in (0, 1, NS-1, NS, NS+1, 2**62-1):
                raw = self.observed(radius)
                before = delta < -radius
                late = delta >= radius
                expected = "before_cutoff" if before else "at_or_after_cutoff" if late else "overlaps_cutoff"
                self.assertEqual(self.assess(raw), expected)
                self.assertEqual(json.loads(raw)["observed_ns"], str(self.now))
                self.assertEqual(json.loads(raw)["max_error_ns"], str(radius))

    def test_crossing_during_read(self):
        self.verified()
        edge = (START+15)*NS
        with patch.object(status, "_now", side_effect=[edge-10, edge]):
            raw = self.observed()
        self.assertEqual(self.assess(raw), "at_or_after_cutoff")

    def test_clock_rollback(self):
        self.verified()
        with patch.object(status, "_now", side_effect=[self.now+10, self.now]):
            self.assertRaises(status.Hold, self.observed)

    def test_no_result(self):
        self.assertRaises(status.Hold, self.observed)
        d = self.b.assess([], pin=self.pin, sighting_pin=None)
        self.assertFalse(d["in_time"])
        self.assertEqual(d["timing"], "no_observation")
        self.journal.record(*ORDER, self.ticket, outcome="inconclusive")
        self.assertRaises(status.Hold, self.observed)

    def test_no_clock_bound(self):
        self.verified()
        self.assertEqual(self.assess(self.observed(None)), "unknown_clock_error")
        for bad in (True, False, -1, 1.0, "0", 2**62):
            self.assertRaises(status.Hold, self.observed, bad)

    def test_mismatched_inputs(self):
        self.verified()
        for param in ("pin", "clock", "observer"):
            self.assertRaises(status.Hold, self.observed, **{param: "0"*64})
        for args in ((b"", ORDER[1]), (ORDER[0], b"replacement"), (b"a"*4097, ORDER[1])):
            self.assertRaises(status.Hold, self.b.observe, self.journal, *args,
                              pin=self.pin, observer=self.b.observer, clock=self.b.clock, max_error_ns=0)

    def test_immutable_schedule_and_result(self):
        self.verified()
        raw = self.observed()
        for param in ("observer", "clock", "lookup", "intent", "journal", "wait",
                      "stop_at", "order_deadline"):
            val = getattr(self.b, param)
            new = replace(self.b, **{param: val+1 if type(val) is int else "f"*64})
            self.assertNotEqual(new.pin(), self.pin)
            self.assertEqual(self.assess(raw, plan=new), "invalid_evidence")
            self.assertEqual(new.assess([raw], pin=new.pin(), sighting_pin=digest(raw))["timing"],
                             "invalid_evidence")
        self.b = replace(self.b, order_deadline=START+61)
        self.pin = self.b.pin()
        self.assertRaises(status.Hold, self.observed)

    def test_order_deadline_caps_worker(self):
        self.b = replace(self.b, stop_at=START+120)
        self.pin = self.b.pin()
        self.verified()
        self.now += 60*NS
        raw = self.observed()
        self.assertEqual(json.loads(raw)["cutoff"], START+60)
        self.assertEqual(self.assess(raw), "at_or_after_cutoff")

    def test_same_event_disagreement(self):
        self.verified()
        a = self.observed()
        self.now += 15*NS
        b = self.observed()
        self.assertEqual(self.assess(b, pinned=digest(a)), "invalid_evidence")
        for readings in permutations([a, b, a]):
            self.assertEqual(self.assess(*readings), "conflicting_copies")
        self.assertEqual(self.assess(a, a), "before_cutoff")
        self.assertEqual(self.assess(b, b), "at_or_after_cutoff")
        self.assertEqual(self.journal.inspect(*ORDER)["reads"], 1)
        self.assertRaises(status.Hold, self.journal.claim, *ORDER, **POLICY)

    def test_controlled_rejections(self):
        self.verified()
        raw = self.observed()
        data = json.loads(raw)
        for k, v in [("schema", "v2"), ("observed_ns", str(self.now-1)),
                     ("observed_ns", str(self.now)+".0"), ("observed_ns", None),
                     ("observed_ns", "0"+str(self.now)), ("local_state", "pending"),
                     ("max_error_ns", True), ("max_error_ns", "０"), ("max_error_ns", "-1"),
                     ("max_error_ns", 0), ("cutoff", float(START+15)), ("clock", "a"*64),
                     ("extra", "ignored")]:
            changed = json.dumps({**data, k:v}, sort_keys=True, separators=(",", ":")).encode()
            self.assertEqual(self.assess(changed), "invalid_evidence")
        for bad in (b"", b"[]", b"{", b"\xff", b"["*700, b"{}"*513, raw+b" ",
                    raw[:-1]+b',"max_error_ns":"0"}'):
            self.assertEqual(self.assess(bad), "invalid_evidence")
        for values in ([raw]*65, [raw.decode()], {raw}, [None], True):
            d = self.b.assess(values, pin=self.pin, sighting_pin=digest(raw))
            self.assertEqual(d["timing"], "invalid_evidence")
