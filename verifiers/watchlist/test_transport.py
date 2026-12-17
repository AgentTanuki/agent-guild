"""Cold transport, strict parsing and cross-process handoff checks."""
import base64
import json
import subprocess
import sys
import unittest

from verifiers.watchlist.buyer import LIMIT, canonical, demo, invoke
from verifiers.watchlist.test_buyer import FictionalOrder, packed

class TransportTests(FictionalOrder, unittest.TestCase):
    def test_demo(self):
        z = demo()
        self.assertEqual(z["original"]["reason"], "checks_passed")
        self.assertEqual(z["one_second_later"]["reason"], "hold_current_use")
        self.assertEqual(z["replaced_time"]["reason"], "unbound_receipt")

    def test_reject_unexpected_input_without_echo(self):
        for data in (b"[]", b"", b"\xff", b" "*(LIMIT+1), b'{"v":0,"v":1}', b'{"v":1e5}',
                     b'{"op":"observe","token":"do_not_echo"}', b"["*2500+b"]"*2500):
            got = invoke(data)
            self.assertEqual(got["reason"], "invalid_local_input")
            self.assertNotIn("do_not_echo", str(got))

    def test_screen(self):
        req = dict(operation="screen", policy=self.order, clock=[self.now.isoformat()]*2,
                   prior="never_attempted", preview=self.sample, payment_required=packed(self.quote))
        self.assertEqual(invoke(canonical(req))["state"], "review_only")
        for changes in ({"prior": "unknown"}, {"authorization": "no"}, {"payment_required": None},
                        {"clock": [self.now.isoformat()]}, {"preview": "url"}):
            self.assertEqual(invoke(canonical(dict(req, **changes)))["state"], "hold")

    def test_stdin_across_processes(self):
        def raw(req):
            p = subprocess.run([sys.executable, "-B", "-m", "verifiers.watchlist.buyer", "--json"],
                               input=canonical(req), capture_output=True, check=True, timeout=10)
            self.assertNotIn(self.plan["order_sha256"].encode(), p.stdout+p.stderr)
            return json.loads(p.stdout)
        observe = dict(operation="observe", policy=self.plan, clock=[self.now.isoformat()]*2,
                       export_b64=base64.b64encode(self.raw).decode())
        first = raw(observe)
        self.assertEqual(first["state"], "hold")
        req = dict(observe, operation="review", saved=first["saved"],
                   expected_receipt_id=first["receipt_id"], clock=[self.final.isoformat()]*2)
        reviewed = raw(req)
        self.assertEqual(reviewed["at_observation"], "condition_met")
        self.assertEqual(reviewed["at_use"], "age_condition_unmet")
        self.assertEqual(reviewed["state"], "hold")
        for changes in ({"export_b64": "x"}, {"export_b64": "e30=="}, {"saved": {}},
                        {"clock": None}, {"expected_receipt_id": ""}, {"operation": "pay"}):
            self.assertEqual(invoke(canonical(dict(req, **changes)))["state"], "hold")
