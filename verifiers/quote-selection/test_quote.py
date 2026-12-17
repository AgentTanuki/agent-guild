"""Synthetic router cases, historical boundaries and local contention."""
import base64
from copy import deepcopy
from itertools import permutations
import json
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from example import (Hold, StatusJournal, binding, example, historical, inspect_once, plan, screen, select)
import agentguild_quote as q
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def b64(s):
    return base64.urlsafe_b64encode(s).rstrip(b"=").decode("ascii")


def jws(payload, key, kid=q._KID):
    header = json.dumps({"alg": "EdDSA", "kid": kid}).encode("utf-8")
    part = b64(header) + "." + b64(payload)
    return part + "." + b64(key.sign(part.encode()))


class Selection(unittest.TestCase):
    def test_both_objectives_in_any_slot(self):
        for a, b in permutations((0, 1)):
            h = [None, None]
            h[a], h[b] = ["5000", None], ["0.009"]
            x = select(h, 10000, objective="clarify")
            self.assertEqual((x["inspect_slot"], x["unverified_alternates"]), (a, [b]))
            self.assertEqual(select(h, 10000, objective="confirm")["inspect_slot"], b)
            self.assertFalse(x["authorizes_payment"])

    def test_consistent_expensive(self):
        h = [["5000", "5000.0"], ["0.009"]]
        self.assertEqual(select(h, 10000, objective="clarify")["inspect_slot"], 1)

    def test_never_silently_divide_a_price(self):
        for row in [["5000"], [None], ["0.010001"], ["5000", None], ["0.00001", "0.09"]]:
            self.assertIsNone(select([row], 10000, objective="clarify")["inspect_slot"])

    def test_multiple_hints_and_ties(self):
        groups = [["0.010", "0.01"], ["0.009"], ["0.009"], ["1.1"], [None], ["0"]]
        self.assertEqual(select(groups, 10000, objective="confirm")["unverified_alternates"], [1, 2, 0])
        self.assertEqual(select(groups, 10000, objective="confirm")["inspect_slot"], 5)

    def test_disputed_low_prices_need_a_fallback(self):
        self.assertIsNone(select([["0", "0.001"], ["1"]], 5000, objective="clarify")["inspect_slot"])

    def test_malformed_inputs(self):
        for raw in ("-1", "false", 0.009, {}, [], 9, True, "+1", "00", "09", "9e-3",
                    " 1", "1.0000001", "1.", "١", "1\n", "9" * 10000, "$1", "0,005"):
            self.assertEqual(select([[raw], ["0"]], 5000, objective="clarify")["reason"], "invalid_profile")
        for groups in ([], [[]], [["1"] * 9], [["1"]] * 33, "1", {}, [None]):
            self.assertIsNone(select(groups, 5, objective="clarify")["inspect_slot"])
        for cap in (1.0, True, 2**53, -1):
            self.assertIsNone(select([["0"]], cap, objective="confirm")["inspect_slot"])
        self.assertIsNone(select([["0"]], 1, objective="pay")["inspect_slot"])


class Observation(unittest.TestCase):
    def setUp(self):
        self.o, self.t = historical()
        self.raw = base64.b64decode(self.o["payment_required"][0])
        self.w = json.loads(self.raw)
        self.until = self.check()["expires"]

    def check(self, resource="flags", cap=10000, o=None, clock=None):
        v = screen(resource, cap, observation=self.o if o is None else o,
                   clock=self.t if clock is None else clock)
        for k in ("authorizes_payment", "executable", "authorizes_retry"):
            self.assertIs(v[k], False)
        return v

    def send(self, w):
        data = w if isinstance(w, bytes) else json.dumps(w).encode()
        return self.check(o=dict(self.o, payment_required=[base64.b64encode(data).decode()]))

    def synthetic(self, key, *, n="12000", kid=q._KID, **override):
        w = deepcopy(self.w)
        item = w["accepts"][0]
        item["amount"] = n
        payload = {k: item[k] for k in ("amount", "asset", "scheme", "network", "payTo")}
        payload.update(version=1, validUntil=self.until, resourceUrl=self.o["url"])
        payload.update(override)
        offer = w["extensions"]["offer-receipt"]["info"]["offers"][0]
        offer["signature"] = jws(json.dumps(payload).encode(), key, kid)
        return self.send(w)

    def test_exact_price_and_cap(self):
        self.assertEqual(self.check(cap=5000)["reason"], "fits_price_cap")
        self.assertEqual(self.check(cap=4999)["reason"], "over_price_cap")
        self.assertEqual(self.check()["atomic_usdc"], 5000)

    def test_verified_alternate_amount(self):
        key = Ed25519PrivateKey.generate()
        self.assertEqual(self.synthetic(key)["reason"], "unverified")
        with patch.object(q, "_PUBLIC", key.public_key()):
            self.assertEqual(self.synthetic(key)["reason"], "over_price_cap")
            self.assertEqual(self.synthetic(key, n="5000")["reason"], "fits_price_cap")

    def test_signed_but_wrong_terms(self):
        key = Ed25519PrivateKey.generate()
        with patch.object(q, "_PUBLIC", key.public_key()):
            for bad in (dict(kid="other"), dict(asset="USDC"), dict(amount="5"), dict(resourceUrl=""),
                        dict(payTo="other"), dict(network="mainnet"), dict(scheme="upto"),
                        dict(validUntil=True), dict(extra="other"), dict(version=True)):
                self.assertEqual(self.synthetic(key, **bad)["reason"], "unverified")
            for n in ("012000", "1.2", 5000, False, "0", "500000000000000000000"):
                self.assertEqual(self.synthetic(key, n=n)["reason"], "unverified")

    def test_freshness_has_two_boundaries(self):
        t = self.until
        self.assertEqual(self.check(clock=[t-301, t-1])["reason"], "fits_price_cap")
        for v in ([t-302, t-1], [t-2, t], [t, t], [t+2, t+5]):
            self.assertEqual(self.check(clock=v)["reason"], "unusable_clock")
        for v in ([t, t-1], [True, t-1], [], [t, t, t], [t, 1.0]):
            self.assertEqual(self.check(clock=v)["reason"], "unverified")

    def test_structural_changes(self):
        for k, v in (("accepts", self.w["accepts"]*2), ("x402Version", 2.0), ("extensions", {}),
                     ("resource", {"url": self.o["url"] + "#"}), ("error", "executable")):
            self.assertEqual(self.send(dict(self.w, **{k: v}))["reason"], "unverified")
        for edit in (dict(amount="12000"), dict(payTo="0x0"), dict(extra={}), dict(maxTimeoutSeconds=300.0)):
            dup = dict(self.w, accepts=[dict(self.w["accepts"][0], **edit)])
            self.assertEqual(self.send(dup)["reason"], "unverified")

    def test_ambiguous_metadata(self):
        for k, v in (("executable", True), ("discovery_only", 1)):
            w = deepcopy(self.w)
            w["extensions"]["agent-guild-discovery"]["info"][k] = v
            self.assertEqual(self.send(w)["reason"], "unverified")
        w = deepcopy(self.w)
        w["extensions"]["bazaar"]["info"]["input"]["queryParams"].clear()
        self.assertEqual(self.send(w)["reason"], "unverified")

    def test_duplicate_fields_and_numbers(self):
        for raw in (b'{"x402Version":2,' + self.raw[1:], b'{"x":NaN,' + self.raw[1:], b'{', b'\x80',
                    b"[" * 3000 + b"]" * 3000, b'{"x":1e800}'):
            self.assertEqual(self.send(raw)["reason"], "unverified")

    def test_signature_structure(self):
        w = deepcopy(self.w)
        offers = w["extensions"]["offer-receipt"]["info"]["offers"]
        good = offers[0]["signature"]
        h, p, s = good.split(".")
        for z in (good + "=", "a.b", h+"."+p+".ABCD", h+".=."+s, h+"."+p+"."+s[1:], None):
            offers[0]["signature"] = z
            self.assertEqual(self.send(w)["reason"], "unverified")
        offers[0]["signature"] = good
        offers[0]["acceptIndex"] = False
        self.assertEqual(self.send(w)["reason"], "unverified")
        offers[0]["acceptIndex"] = 0
        offers.append(dict(offers[0]))
        self.assertEqual(self.send(w)["reason"], "unverified")

    def test_different_resource(self):
        url = q.target("check")
        self.assertEqual(self.check("check", o=dict(self.o, url=url))["reason"], "unverified")
        for r in ("flags?min_suspicion=0.4", self.o["url"], "", None, []):
            self.assertEqual(self.check(r)["reason"], "unverified")

    def test_transport(self):
        for status in (200, 301, 405, 429, 500, 503, 402.0):
            self.assertEqual(self.check(o=dict(self.o, status=status))["reason"], "unverified")
        for z in ([], self.o["payment_required"] * 2, "", ["A" * 16385], [None], [""]):
            self.assertEqual(self.check(o=dict(self.o, payment_required=z))["reason"], "unverified")
        for z in (dict(self.o, method="GET"), dict(self.o, receipt="x"), dict(self.o, url=""), [], {}):
            self.assertEqual(self.check(o=z)["reason"], "unverified")


class Team(unittest.TestCase):
    def setUp(self):
        self.d = TemporaryDirectory()
        self.addCleanup(self.d.cleanup)
        self.path = Path(self.d.name) / "hold.db"
        self.journal = StatusJournal(self.path, StatusJournal.create(self.path))
        self.intent = secrets.token_bytes(32)
        self.deadline = int(time.time()) + 60
        plan(self.journal, self.intent, "flags", deadline=self.deadline)

    def get(self, name="flags", *, read=None, **flags):
        safety = dict(verified_free_read=True, payment_disabled=True, redirects_disabled=True)
        safety.update(flags)
        return inspect_once(self.journal, self.intent, name,
                            read_head=self.fail if read is None else read, **safety)

    def test_no_permission(self):
        for flag in ("verified_free_read", "payment_disabled", "redirects_disabled"):
            for bad in (1, None, False):
                with self.assertRaises(Hold):
                    self.get(**{flag: bad})
        self.assertEqual(self.journal.inspect(self.intent, binding(self.intent, "flags"))["reads"], 0)

    def test_modified_plan_or_target(self):
        with self.assertRaises(Hold):
            plan(self.journal, self.intent, "check", deadline=self.deadline)
        with self.assertRaises(Hold):
            self.get("check")
        with self.assertRaises(ValueError):
            self.get("https://other.example")
        with self.assertRaises(ValueError):
            binding(b"a", "flags")

    def test_lost_answer(self):
        def lost(_):
            raise TimeoutError
        with self.assertRaises(TimeoutError):
            self.get(read=lost)
        with self.assertRaises(Hold):
            self.get()

    def test_no_takeover(self):
        self.journal.claim(self.intent, binding(self.intent, "flags"), verified_free_read=True,
                           payment_disabled=True, redirects_disabled=True)
        with self.assertRaises(Hold):
            self.get()

    def test_different_journal(self):
        self.journal = StatusJournal(self.path, "x" * 64)
        with self.assertRaises(Hold):
            self.get()

    def test_contention(self):
        r = example()
        self.assertEqual((r["offline_fixture_calls"], r["workers"], r["network_requests"]), (1, 8, 0))


if __name__ == "__main__":
    unittest.main()
