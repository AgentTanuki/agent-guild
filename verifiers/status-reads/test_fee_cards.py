"""Offline regression tests for the synthetic zero-price and unknown comparison."""
import json
import unittest

from fee_cards import HERE, WINDOW, compare_status_price, examples

ZERO, UNKNOWN = (HERE / "fee-cards.jsonl").read_bytes().splitlines()


def encode(d):
    return json.dumps(d, separators=(",", ":")).encode()


class PriceCards(unittest.TestCase):
    def check(self, raw, expected="hold", **override):
        v = compare_status_price(raw, **(WINDOW | override))
        self.assertEqual(v["action"], expected)
        for key in ["authorizes_read", "authorizes_payment", "authorizes_replay", "delivery_proven"]:
            self.assertIs(v[key], False)
        return v

    def test_exact_examples(self):
        self.assertEqual(self.check(ZERO, "verify_binding_locally")["must_finish_before"], 1800000060)
        self.assertEqual(self.check(UNKNOWN)["reason"], "explicit_unknown")
        view = examples()
        self.assertEqual(len(view), 6)
        self.assertEqual([k for k,v in view.items() if v["action"] != "hold"], ["zero"])

    def test_unknown_survives_a_copy(self):
        a = self.check(encode(json.loads(UNKNOWN)))
        b = self.check(b'{"status_idempotent":true}')
        self.assertEqual(a["status_fee"], b["status_fee"])
        self.assertEqual((a["reason"], b["reason"]), ("explicit_unknown", "absent_fee"))
        self.assertEqual(self.check(b'{"status_fee":null}')["reason"], "unrecognized_or_conflicting_terms")

    def test_no_coercion(self):
        for amt in [None, False, "0.0", "01", " 0", "0\u0000", "０", "1000", 0, [], {}]:
            card = json.loads(ZERO)
            card["status_fee"]["amount"] = amt
            self.check(encode(card))

    def test_each_field_required(self):
        orig = json.loads(ZERO)
        for key in orig["status_fee"]:
            c = json.loads(ZERO)
            del c["status_fee"][key]
            self.check(encode(c))
        del orig["status_idempotent"]
        self.check(encode(orig))

    def test_each_enum_is_local_to_scope(self):
        for key, val in [("scope","account"), ("method","POST"), ("unit","credits"),
                         ("source","assumed"), ("key","settlement_id"), ("billing","allowance"),
                         ("status_fee","unknown")]:
            c = json.loads(ZERO)
            c["status_fee"][key] = val
            self.check(encode(c))

    def test_no_implicit_idempotence(self):
        for val in (1, False, "true", None, [True]):
            self.check(encode(dict(json.loads(ZERO), status_idempotent=val)))

    def test_receipt_consistency(self):
        for v in ("changed", "unknown", True, "none", None, "0", [], {}):
            self.check(ZERO, meter=v)
        args = {k:v for k,v in WINDOW.items() if k != "meter"}
        self.assertEqual(compare_status_price(ZERO, **args)["reason"], "meter_unknown")

    def test_both_boundaries_exclusive_finish(self):
        start = 1800000000
        for t in (start-1, start, start+55, start+60):
            self.assertEqual(self.check(ZERO, now=t)["reason"], "outside_window")
        for t in (start+1, start+54):
            self.check(ZERO, "verify_binding_locally", now=t)
        self.check(ZERO, "verify_binding_locally", now=start, clock_error=0)

    def test_authority_and_session_can_shorten_window(self):
        for item in ("session_until", "trusted_until"):
            self.check(ZERO, **{item:1800000059})
            self.check(ZERO, "verify_binding_locally", **{item:1800000060})

    def test_stale_bad_or_unsafe_clock(self):
        for k in ("now", "read_budget", "clock_error", "session_until", "trusted_until"):
            for value in [1.25, "1", True, False, None, -1, 10**19]:
                self.check(ZERO, **{k:value})
        self.check(ZERO, read_budget=0)
        for a,b in [(1,1), (1800000000, False), (1, 10**18), (None, 10), (100, 50)]:
            card = json.loads(ZERO)
            card["status_fee"].update(observed_at=a, valid_until=b)
            self.check(encode(card))

    def test_reject_mixed_or_ambiguous(self):
        for k in ("fee_atomic", "status_read", "amount", "other_cost"):
            self.check(encode({**json.loads(ZERO), k: "0"}))
        self.check(ZERO.replace(b'"amount":', b'"amount":"2","amount":'))
        self.check(ZERO.replace(b'{"status_idempotent":', b'{"status_idempotent":false,"status_idempotent":'))
        self.check(ZERO.replace(b"1800000000", b"1800000000.0"))
        for raw in (None, b"false", b"null", ZERO + ZERO, b"\xff", b"["*5000, b" "*8193 + ZERO):
            self.check(raw)

    def test_metered_not_free_even_if_repeat_could_be(self):
        doc = json.loads((HERE / "prepaid.json").read_bytes())
        for label in ("free","priced"):
            p = doc[label]["policy"]["fields"]
            c = {k:p[k] for k in ("status_idempotent","status_fee")}
            self.assertEqual(self.check(encode(c))["reason"], "metered")
