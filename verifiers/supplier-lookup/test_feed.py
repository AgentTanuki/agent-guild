"""Check parsing, issuer pinning and route consistency without network access."""
import base64
from hashlib import sha256
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import read_feed as api


def encode(b):
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def build(private, changes=None, header=None, row=None, signed=None):
    capability = "sample-work"
    entry = {"capability": capability,
             "demand_id": "dem_" + sha256(("agent-guild/demand/" + capability).encode()).hexdigest()[:16],
             "supplied": 4, "declared_endpoint": 2, "verified_reachable": 0, "lookups": 5,
             "heuristic_lookups": 4, "verified_lookups": 1, "genuine_lookups": 5,
             "qualified_supplied_lookups": 1}
    entry.update(row or {})
    page = {"schema": api.SCHEMA, "feed_version": 1, "page": 1, "total": 1,
            "per_page": 200, "measurement_version": "demand-history-v2",
            "measurement_coverage": {"history_complete": True}, "entries": [entry],
            "supplier_path": {"not_returned": "https://fictional.invalid/"}}
    page.update(changes or {})
    h = sha256(api.canonical(page)).hexdigest()
    a = {"alg": "EdDSA", "kid": api.ISSUER}
    b = {"feed": api.SCHEMA, "feed_version": 1, "total": page["total"],
         "page": page["page"], "content_sha256": h}
    a.update(header or {})
    b.update(signed or {})
    msg = encode(api.canonical(a)) + "." + encode(api.canonical(b))
    page["integrity"] = {"content_sha256": h, "kid": api.ISSUER,
                         "did_document": "/.well-known/did.json",
                         "jws": msg + "." + encode(private.sign(msg.encode()))}
    return api.canonical(page)


class Local(unittest.TestCase):
    def setUp(self):
        self.key = Ed25519PrivateKey.generate()
        self.public = self.key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw)

    def read(self, data, cap="sample-work"):
        with patch.object(api, "PUBLIC", self.public):
            return api.inspect(data, cap)

    def test_pin_cannot_be_replaced_by_page(self):
        with self.assertRaises(InvalidSignature):
            api.inspect(build(self.key), "sample-work")

    def test_key_mismatch(self):
        with self.assertRaises(InvalidSignature):
            self.read(build(Ed25519PrivateKey.generate()))

    def test_gap(self):
        result = self.read(build(self.key))
        self.assertEqual(result["state"], "no_verified_route")
        self.assertEqual(result["asks"], {"heuristic": 4, "with_caller_proof": 1})
        self.assertIsNone(result["customer_count"])
        self.assertIsNone(result["as_of"])
        self.assertEqual(result["authorized_actions"], [])
        self.assertFalse(result["funded_job_established"])
        self.assertNotIn("fictional", str(result))

    def test_absence_is_inconclusive(self):
        self.assertEqual(self.read(build(self.key), "other")["state"], "not_in_page")

    def test_zero_endpoint(self):
        raw = build(self.key, row={"declared_endpoint": 0})
        self.assertEqual(self.read(raw)["state"], "no_endpoint_declared")

    def test_no_members(self):
        raw = build(self.key, row={"declared_endpoint": 0, "supplied": 0})
        self.assertEqual(self.read(raw)["state"], "no_registered_supplier")

    def test_refuse_different_names(self):
        for cap in ["", "SAMPLE-WORK", "sample work", "a" * 65, "sample-work\n", 4]:
            with self.subTest(cap=cap), self.assertRaises(ValueError):
                self.read(build(self.key), cap)

    def test_header_and_payload(self):
        for args in [{"header": {"kid": "bad"}}, {"header": {"alg": "unknown"}},
                     {"signed": {"total": True}}, {"signed": {"extra": "extra"}},
                     {"signed": {"page": 2}}, {"signed": {"content_sha256": "different"}}]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.read(build(self.key, **args))

    def test_partial_pages(self):
        for fragment in [{"total": 2}, {"feed_version": True}, {"page": 2},
                         {"measurement_coverage": {"history_complete": False}},
                         {"per_page": 1}, {"measurement_version": "another"}]:
            with self.subTest(fragment=fragment), self.assertRaises(ValueError):
                self.read(build(self.key, changes=fragment))

    def test_wrong_counts(self):
        for field, value in [("declared_endpoint", 5), ("lookups", 3), ("verified_reachable", 1),
                             ("genuine_lookups", 2), ("heuristic_lookups", -1),
                             ("verified_lookups", True), ("qualified_supplied_lookups", 6),
                             ("demand_id", "different")]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.read(build(self.key, row={field: value}))

    def test_modified_rows(self):
        with self.assertRaises(ValueError):
            self.read(build(self.key).replace(b'"supplied":4', b'"supplied":3'))

    def test_signed_keys_are_unique(self):
        obj = json.loads(build(self.key))
        rows = obj["entries"] * 2
        with self.assertRaises(ValueError):
            self.read(build(self.key, changes={"total": 2, "entries": rows}))

    def test_ignore_unsigned_hints(self):
        raw = build(self.key)
        page = json.loads(raw)
        page["integrity"]["added"] = "date that was never signed"
        self.assertEqual(self.read(raw), self.read(api.canonical(page)))

    def test_input_domain(self):
        for data in [b"{}", b'{"x":1,"x":2}', b'{"x":1.0}', b'{"x":Infinity}',
                     b'{"x":9007199254740992}', b'{"\\u00ff":1}', b"x" * (api.LIMIT + 1)]:
            with self.subTest(size=len(data)), self.assertRaises((ValueError, KeyError)):
                self.read(data)

    def test_routes_and_hash(self):
        routes = json.loads((HERE / "routes.json").read_bytes())
        self.assertEqual(routes["authorized_actions"], [])
        self.assertFalse(routes["default_network"])
        info = routes["discovery"]
        self.assertEqual(routes["origin"] + info["path"], api.FEED)
        self.assertEqual(info["sha256"], sha256((HERE / "read_feed.py").read_bytes()).hexdigest())
        s = routes["supplier_path"]
        self.assertEqual(s["prove_identity"], s["claim_passport"]["prove_control"])
        self.assertEqual(s["prove_identity"]["path"], "/agents/{id}/prove/verify")
        self.assertFalse(s["declare_endpoint"]["body"]["verify"])
        for action in [k for p in (s, s["claim_passport"]) for k in p.values()
                       if isinstance(k, dict) and "path" in k]:
            self.assertRegex(action["path"], r"^/[a-z{}_/]+$")
            self.assertTrue(action["free"])


if __name__ == "__main__":
    unittest.main()
