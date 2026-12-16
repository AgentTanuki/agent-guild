"""Run in this directory with Python's unittest discovery."""
import json
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from example import NS, START, ORDER, POLICY, run, status


class Timing(TestCase):
    def setUp(self):
        self.now = START*NS
        stack = ExitStack()
        self.addCleanup(stack.close)
        folder = stack.enter_context(TemporaryDirectory())
        stack.enter_context(patch.object(status, "_now", lambda: self.now))
        self.path = Path(folder)/"status.sqlite"
        self.pin = status.StatusJournal.create(self.path)
        self.owner = self.fresh()
        self.owner.watch(*ORDER, max_reads=1, min_interval=2, deadline=START+60)

    def fresh(self):
        return status.StatusJournal(self.path, self.pin)

    def ask(self, seconds):
        state = self.fresh().wait_plan(*ORDER, stop_at=START+seconds)
        for field in ("authorizes_payment", "authorizes_replay", "authorizes_read"):
            self.assertIs(state[field], False)
        self.assertEqual(json.loads(json.dumps(state)), state)
        return state

    def test_example(self):
        self.assertEqual(run(), dict(
            at_15=["stop_unresolved", "wait_for_local_record"],
            at_30=["result_seen_after_cutoff", "result_seen"],
            reserved=1, sent=0, spent=0))

    def test_check_never_claims(self):
        for _ in range(5):
            self.assertEqual(self.ask(3)["decision"], "review_free_terms")
        self.assertEqual(self.ask(3)["reserved_reads"], 0)

    def test_exact_boundary(self):
        self.owner.claim(*ORDER, **POLICY)
        for t in (1, 3, 5, 13, 30, 59, 60, 120):
            limit = (START+min(t, 60))*NS
            self.now = limit-1
            self.assertEqual(self.ask(t)["decision"], "wait_for_local_record")
            self.now += 1
            v = self.ask(t)
            self.assertEqual(v["decision"], "stop_unresolved")
            self.assertEqual(v["cutoff"]*NS, limit)
            self.assertEqual(v["local_state"], "in_flight")
            self.assertEqual(v["reserved_reads"], 1)

    def test_restart_keeps_cutoff(self):
        self.owner.claim(*ORDER, **POLICY)
        self.now += 15*NS
        for _ in range(3):
            self.assertEqual(self.ask(15)["decision"], "stop_unresolved")
            self.assertEqual(self.ask(20)["decision"], "wait_for_local_record")
            self.assertRaises(status.Hold, self.fresh().claim, *ORDER, **POLICY)

    def test_late_observation_of_earlier_marker(self):
        ticket = self.owner.claim(*ORDER, **POLICY)
        self.now += NS
        self.owner.record(*ORDER, ticket, outcome="verified_result")
        self.now += NS
        state = self.ask(2)
        self.assertEqual(state["decision"], "result_seen_after_cutoff")
        self.assertEqual(int(state["recorded_ns"])+NS, int(state["observed_ns"]))
        self.assertEqual(self.ask(3)["decision"], "result_seen")

    def test_original_ticket_only(self):
        ticket = self.owner.claim(*ORDER, **POLICY)
        self.now += 65*NS
        self.assertRaises(status.Hold, self.fresh().record, *ORDER, b"fiction", outcome="verified_result")
        self.assertEqual(self.ask(90)["decision"], "stop_unresolved")
        self.owner.record(*ORDER, ticket, outcome="verified_result")
        self.assertEqual(self.ask(90)["decision"], "result_seen_after_cutoff")
        self.assertRaises(status.Hold, self.owner.record, *ORDER, ticket, outcome="verified_result")

    def test_earliest_review_misses_cutoff(self):
        other = b"separate-order", b"separate-task"
        self.owner.watch(*other, max_reads=1, min_interval=2, deadline=START+60, initial_wait=9)
        def read(t):
            return self.fresh().wait_plan(*other, stop_at=START+t)
        self.assertEqual(read(9)["decision"], "stop_unresolved")
        self.assertIsNone(read(9)["review_at_ns"])
        self.assertEqual(read(10)["decision"], "wait_to_review")
        self.assertEqual(read(10)["review_at_ns"], str((START+9)*NS))

    def test_pending_cannot_expand_the_plan(self):
        ticket = self.owner.claim(*ORDER, **POLICY)
        self.owner.record(*ORDER, ticket, outcome="pending", retry_after_seconds=1)
        self.assertEqual(self.ask(4)["decision"], "stop_unresolved")
        self.assertEqual(self.ask(4)["local_state"], "limit_reached")

    def test_payment_required_is_terminal(self):
        ticket = self.owner.claim(*ORDER, **POLICY)
        self.owner.record(*ORDER, ticket, outcome="payment_required")
        self.assertEqual(self.ask(5)["decision"], "stop_unresolved")
        self.assertRaises(status.Hold, self.owner.claim, *ORDER, **POLICY)

    def test_wrong_identity_and_binding(self):
        other = status.StatusJournal(self.path, "x"*64)
        self.assertRaises(status.Hold, other.wait_plan, *ORDER, stop_at=START+1)
        for a, b in ((b"other", ORDER[1]), (ORDER[0], b"other")):
            self.assertRaises(status.Hold, self.fresh().wait_plan, a, b, stop_at=START+1)

    def test_bad_clock(self):
        for stop in (True, -4, 0, None, 2**32, 1.5):
            self.assertRaises(status.Hold, self.owner.wait_plan, *ORDER, stop_at=stop)
        self.now -= 1
        self.assertRaises(status.Hold, self.ask, 10)

    def test_clock_crosses_limit_during_read(self):
        self.owner.claim(*ORDER, **POLICY)
        with patch.object(status, "_now", side_effect=[self.now, self.now+NS]):
            self.assertEqual(self.ask(1)["decision"], "stop_unresolved")
        with patch.object(status, "_now", side_effect=[self.now+NS, self.now]):
            self.assertRaises(status.Hold, self.ask, 1)
