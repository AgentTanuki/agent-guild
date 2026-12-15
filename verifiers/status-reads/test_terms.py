"""Offline acceptance boundaries, signature tests and the shared polling journal."""
from copy import deepcopy
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import json
import sys
import unittest

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "sdk"))
from agentguild_status import Hold, StatusJournal  # noqa: E402
from agentguild_status_terms import (FIELDS, binding, catalogue, parse, signing_bytes,
                                     verify)  # noqa: E402
from check_catalogue import screen  # noqa: E402

S = json.loads((HERE / "sample.json").read_bytes())
START = 1_800_000_000
END = START + 60


def raw(doc):
    return json.dumps(doc).encode()


def digest(**changes):
    c = {**S["context"], **changes}
    return binding(**{k: bytes.fromhex(v) if k == "quote_digest" else v.encode()
                      for k, v in c.items()})


def controls():
    return dict(expected_binding=digest(), public_key=bytes.fromhex(S["public_key"]),
                now=START + 1, clock_error=1, read_budget=4, trusted_until=END + 30,
                access="session", key="operation_id", session_until=END + 15)


class Terms(unittest.TestCase):
    def setUp(self):
        self.doc = deepcopy(S["example"])
        self.terms = self.doc["status_read"]
        self.args = controls()

    def verdict(self, code, *, payload=None, **changes):
        report = verify(raw(self.doc) if payload is None else payload, **{**self.args, **changes})
        self.assertEqual(report["reason"], code)
        self.assertIs(report["signed_zero_price"], code == "signed_zero_price")
        for key in ("authorizes_read", "authorizes_payment", "authorizes_replay", "delivery_proven"):
            self.assertIs(report[key], False)
        if code != "signed_zero_price":
            self.assertIsNone(report["must_finish_before"])
        return report

    def replace_signed(self, **changes):
        key = Ed25519PrivateKey.generate()
        self.terms.update(changes)
        self.args["public_key"] = key.public_key().public_bytes_raw()
        self.doc["signature"] = key.sign(signing_bytes(self.terms, digest())).hex()

    def test_fields(self):
        lint = catalogue(self.doc)
        self.assertTrue(lint["complete"] and lint["advertises_zero"] and lint["job_key"])
        self.assertFalse(lint["authorizes_read"])
        self.assertEqual(set(FIELDS), set(self.terms))

    def test_all_missing(self):
        for item in (None, [], False, {"status_url": "fake"}, {"status_read": "free"}):
            r = catalogue(item)
            self.assertFalse(r["complete"])
            self.assertEqual(r["missing"], list(FIELDS))

    def test_missing_one(self):
        for k in FIELDS:
            obj = deepcopy(self.doc)
            obj["status_read"].pop(k)
            self.assertEqual(catalogue(obj)["missing"], [k])
            self.verdict("incomplete_terms", payload=raw(obj))

    def test_confusable_values(self):
        for field, vals in {
                "idempotent": [1, 0, "true"], "terminal_immutable": ["yes", 1],
                "asset": [self.terms["asset"].upper(), "USDC", []], "access": ["", "token"],
                "key": ["", "payment_id", "anonymous"], "v": [True, 2], "method": ["POST", "get"],
                "starts_at": [0, None, True, "1", 2**53], "expires_at": [0, -1, False, "2"],
                "fee_atomic": ["-1", "01", "0.0", "+0", "0\n", "０", "1"*19, 0, True, "unavailable"],
                "first_after_expiry_atomic": [None, 0, False, "paid", "1e3", "", "00", {}],
                }.items():
            for val in vals:
                obj = deepcopy(self.doc)
                obj["status_read"][field] = val
                self.assertIn(field, catalogue(obj)["invalid"])
                self.verdict("incomplete_terms", payload=raw(obj))

    def test_extra_terms(self):
        self.terms["override"] = "free"
        self.assertEqual(catalogue(self.doc)["invalid"], ["unexpected_field"])
        self.verdict("incomplete_terms")

    def test_extra_sibling(self):
        self.doc["public_key"] = S["public_key"]
        self.verdict("incomplete_terms")

    def test_ill_formed(self):
        for item in [b"", b"\xff", b"[]", b" "*8193, b'{"fee":true,"fee":0}',
                     b'{"a":{"v":0,"\\u0076":1}}', b'{"v":1.0}', b'{"a":NaN}', b"["*1800]:
            self.verdict("invalid_json", payload=item)

    def test_delimited_context(self):
        self.assertNotEqual(digest(order="ab", status_id="c"), digest(order="a", status_id="bc"))

    def test_empty_binding_input(self):
        for k in S["context"]:
            with self.assertRaises(ValueError):
                digest(**{k: ""})

    def test_binding_change(self):
        for k, v in S["context"].items():
            self.verdict("different_binding", expected_binding=digest(**{k: "00"*32 if k == "quote_digest"
                                                                        else v + "X"}))
        self.verdict("different_binding", expected_binding=digest(
            target="https://seller.invalid/status?task=9&batch=2"))

    def test_self_declared_key(self):
        self.verdict("missing_pinned_key", public_key=None)
        self.verdict("bad_signature", public_key=Ed25519PrivateKey.generate().public_key().public_bytes_raw())

    def test_signature(self):
        for bad in ("f"*128, "", "0"*126, "aa"*64 + "\n"):
            self.doc["signature"] = bad
            self.verdict("bad_signature")

    def test_lint_cannot_substitute_for_signature(self):
        self.terms["first_after_expiry_atomic"] = "0"
        self.assertTrue(catalogue(self.doc)["complete"])
        self.verdict("bad_signature")

    def test_priced_to_free_tampering(self):
        self.doc = deepcopy(S["priced"])
        self.doc["status_read"]["fee_atomic"] = "0"
        self.verdict("bad_signature")

    def test_priced(self):
        self.verdict("priced_read", payload=raw(S["priced"]))
        self.assertFalse(catalogue(S["priced"])["advertises_zero"])

    def test_closed_at_end(self):
        self.verdict("signed_zero_price", payload=raw(S["closed"]))
        self.verdict("expired", payload=raw(S["closed"]), now=END)

    def test_non_idempotent(self):
        self.replace_signed(idempotent=False)
        self.verdict("non_idempotent")

    def test_mutable_terminal_claim_no_cache_or_delivery_privilege(self):
        self.replace_signed(terminal_immutable=False)
        self.verdict("signed_zero_price")

    def test_unknown_scope(self):
        self.verdict("different_scope", key="settlement_id")
        self.verdict("different_scope", access="public")
        self.verdict("unknown_session_scope", session_until=None)

    def test_payment_only(self):
        self.replace_signed(key="settlement_id")
        self.verdict("settlement_only", key="settlement_id")

    def test_unbound_public_session(self):
        self.replace_signed(key="client_key", access="public")
        self.verdict("unknown_session_scope", key="client_key", access="public")
        self.verdict("signed_zero_price", key="client_key", access="public", session_until=None)

    def test_invalid_bounds(self):
        for key in ("now", "trusted_until", "read_budget", "clock_error"):
            for v in (None, False, -1, 1.2, 2**55):
                self.verdict("unknown_time_bound", **{key: v})
        self.verdict("unknown_time_bound", read_budget=0)

    def test_start(self):
        self.verdict("not_yet_valid", now=START-1)
        self.verdict("not_yet_valid", now=START)
        self.verdict("signed_zero_price", now=START, clock_error=0)

    def test_boundary(self):
        self.verdict("signed_zero_price", now=END-6)
        self.verdict("insufficient_time", now=END-5)
        self.verdict("insufficient_time", now=END-1)
        self.verdict("expired", now=END)
        self.verdict("expired", now=END+1)

    def test_even_if_next_fee_zero(self):
        self.replace_signed(first_after_expiry_atomic="0")
        self.verdict("expired", now=END)

    def test_earliest_deadline(self):
        for k in ("trusted_until", "session_until"):
            self.verdict("insufficient_time", **{k: START+6})
            r = self.verdict("signed_zero_price", **{k: START+7})
            self.assertEqual(r["must_finish_before"], START+7)
        self.verdict("local_expiry", trusted_until=START)
        self.verdict("session_expired", session_until=START)

    def test_empty_window(self):
        self.terms["expires_at"] = START
        self.assertEqual(catalogue(self.doc)["invalid"], ["empty_window"])
        self.verdict("incomplete_terms")

    def test_diagnostics_do_not_echo(self):
        lines = (b'{"unknown":"discardme"}\n' + b"x"*33000 + b"\n" + raw(self.doc) + b"\r\n")
        rows = list(screen(BytesIO(lines)))
        self.assertEqual([r["complete"] for r in rows], [False, False, True])
        self.assertNotIn(b"discardme", raw(rows))
        self.assertNotIn(self.doc["signature"].encode(), raw(rows))

    def test_decimal_outside_terms(self):
        obj = {"amount": 0.25, "nested": [{"weight": 1.5}], **self.doc}
        line, = screen(BytesIO(raw(obj)))
        self.assertTrue(line["complete"])
        self.verdict("invalid_json", payload=raw(obj))

    def test_catalogue_does_not_round_amounts_and_times(self):
        for field, value in (("fee_atomic", 0.0), ("expires_at", float(END)),
                             ("v", 1.0), ("first_after_expiry_atomic", 0.0001)):
            fields = {**self.terms, field: value}
            line, = screen(BytesIO(raw({"status_read": fields, "aux": 0.25})))
            self.assertEqual(line["invalid"], [field])
            self.assertFalse(line["complete"])

    def test_no_numeric_underflow_or_duplicate_key(self):
        rows = list(screen(BytesIO(b'{"status_read":{"fee_atomic":1e-4000}}\n'
                                  b'{"a":1.1,"a":0.0}\n{"a":NaN}\n')))
        self.assertIn("fee_atomic", rows[0]["invalid"])
        for r in rows[1:]:
            self.assertEqual(r["invalid"], ["invalid_json_or_size"])

    def test_one_slot_and_recheck_on_wake(self):
        now = START + 1
        secret = bytes.fromhex(digest())
        with TemporaryDirectory() as home, patch("agentguild_status._now", side_effect=lambda: now*10**9):
            path = Path(home)/"local.sqlite"
            pin = StatusJournal.create(path)
            j = StatusJournal(path, pin)
            intent = b"synthetic-intent"
            j.watch(intent, secret, max_reads=4, min_interval=1, deadline=END)
            initial = self.verdict("signed_zero_price", now=now)
            flags = dict(verified_free_read=initial["signed_zero_price"],
                         payment_disabled=True, redirects_disabled=True)
            ticket = j.claim(intent, secret, **flags)
            with self.assertRaises(Hold):
                StatusJournal(path, pin).claim(intent, secret, **flags)
            now = END-1
            self.verdict("insufficient_time", now=now)
            j.record(intent, secret, ticket, outcome="inconclusive")
            with self.assertRaises(Hold):
                j.claim(intent, secret, **flags)
            self.assertEqual(j.inspect(intent, secret)["reads"], 1)


if __name__ == "__main__":
    unittest.main()
