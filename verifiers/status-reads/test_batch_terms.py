"""A status clock, a later settlement clock and a whole-batch maximum."""
from copy import deepcopy
from hashlib import sha256
from itertools import permutations
import json
import unittest

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from batch_example import ABSENT, CEILING, HERE, S, START, UNKNOWN, ZERO, example, local
from agentguild_batch_terms import binding, compare_batch, quote_budget, signing_bytes

FLAGS = ("authorizes_read", "authorizes_payment", "authorizes_replay",
         "budget_reserved", "delivery_proven")


def wire(value):
    return json.dumps(value, separators=(",", ":")).encode()


def digest(i):
    return sha256(str(i).encode()).hexdigest()


class BatchPrice(unittest.TestCase):
    def check(self, reason, cap=CEILING, card=ZERO, **changes):
        value = compare_batch(card, cap, **(local() | changes))
        for name in FLAGS:
            self.assertIs(value[name], False)
        self.assertEqual(value["reason"], reason)
        candidate = reason == "zero_ceiling_candidate"
        self.assertEqual(value["action"], "verify_binding_locally" if candidate else "hold")
        self.assertEqual(value["batch_step"], value["action"])
        return value

    def test_canonical_binding_and_signature(self):
        self.assertEqual(binding(**S["context"]), "9a936daa47ca0acc038fc1e6a35498a2a20422bcece5ae5f06372cd7ea0878bb")
        v = self.check("zero_ceiling_candidate")
        self.assertTrue(v["verified_batch_signature"])
        self.assertEqual(v["read_must_finish_before"], START+60)
        self.assertEqual(v["batch_must_finish_before"], START+120)
        d = deepcopy(S["document"])
        d["terms"] = dict(reversed(list(d["terms"].items())))
        self.check("zero_ceiling_candidate", wire(d))

    def test_requested_rows(self):
        ex = example()
        self.assertEqual(json.loads((HERE / "batch-decisions.json").read_bytes()), ex)
        rows = list(ex["no_batch_terms"].values())
        self.assertEqual([x["status_reason"] for x in rows], [
            "candidate", "explicit_unknown", "absent_fee", "outside_window", "meter_changed", "meter_unknown"])
        self.assertTrue(all(x["batch_step"] == "hold" for x in rows))
        self.assertEqual([x["action"] for x in ex["with_batch_terms"].values()],
                         ["verify_binding_locally", "hold", "hold"])
        self.assertEqual(ex["original_quotes"]["shortfall_atomic"], "100")

    def test_unknown_preserved(self):
        for card, reason in ((UNKNOWN, "explicit_unknown"), (ABSENT, "absent_fee")):
            self.assertEqual(self.check("status_held", card=card)["status_reason"], reason)
        self.check("missing_batch_ceiling", None)

    def test_read_ends_earlier(self):
        self.check("status_held", now=START+55)
        self.check("status_held", session_until=START+59)
        self.check("status_held", trusted_until=START+59)
        self.check("status_held", clock_error=2)
        self.check("status_held", meter="unknown")
        self.check("status_held", meter="changed")

    def test_short_ceiling(self):
        self.check("outside_batch_window", settlement_by=START+119)
        self.check("outside_batch_window", ceiling_trusted_until=START+119)
        self.check("zero_ceiling_candidate", clock_error=0, settlement_by=START+119)
        self.check("settlement_before_read_deadline", settlement_by=START+57)

    def test_coverage_must_have_begun(self):
        card = json.loads(ZERO)
        card["status_fee"]["observed_at"] = START-10
        self.check("ceiling_not_yet_valid", card=wire(card), now=START, clock_error=1)

    def test_unspecified_and_lossy_timestamps(self):
        for k in ["settlement_by", "ceiling_trusted_until"]:
            for x in [None, False, 0.1, -1, 0, 253402300800, "120", [], {}]:
                self.check("missing_settlement_bound", **{k: x})

    def test_check_current_pair(self):
        a, b = local()["rows"]
        self.check("different_operation", status_binding=b["status_binding"])
        self.check("different_operation", order=b["order"])
        self.check("zero_ceiling_candidate", order=b["order"], status_binding=b["status_binding"])
        self.check("different_operation", order="other")
        self.check("different_batch", rows=[a])
        self.check("different_batch", rows=[a, dict(b, quoted_atomic="11096")])

    def test_permutations_preserve_set_only(self):
        for order in permutations(local()["rows"]):
            self.check("zero_ceiling_candidate", rows=order)
        a, b = local()["rows"]
        self.check("duplicate_member", rows=[a, a])
        self.check("duplicate_member", rows=[a, dict(b, order=a["order"])])
        self.check("duplicate_member", rows=[a, dict(b, status_binding=a["status_binding"])])
        self.check("invalid_member", rows=[a, dict(b, access="ambiguous")])

    def test_different_context(self):
        for k in ("seller", "principal", "batch"):
            self.check("different_batch", **{k: digest(98)})
            self.check("missing_context", **{k: None})
        self.check("missing_pinned_key", public_key=b"")
        self.check("bad_signature", public_key=bytes(32))

    def test_signature_and_binding_changes(self):
        for key, value in (("source", "directory"), ("v", True), ("asset", "USDC"),
                           ("coverage", "requests_only"), ("fee_scope", "batch_member")):
            d = deepcopy(S["document"])
            d["terms"][key] = value
            self.assertEqual(compare_batch(ZERO, wire(d), **local())["action"], "hold")
        self.check("bad_signature", wire(dict(S["document"], signature="0"*128)))
        for key, value in (("valid_until", START+300), ("fee_scope", "operation"),
                           ("fee_ceiling", dict(unit="USDC", amount="1"))):
            d = deepcopy(S["document"])
            d["terms"][key] = value
            self.check("bad_signature", wire(d))

    def test_real_signature_can_still_hold(self):
        key = Ed25519PrivateKey.generate()
        for patch, reason in [({"fee_scope": "operation"}, "operation_only"),
                              ({"fee_ceiling": {"unit": "USDC", "amount": "1"}}, "nonzero_ceiling")]:
            d = deepcopy(S["document"])
            d["terms"].update(patch)
            d["signature"] = key.sign(signing_bytes(d["terms"], d["binding_sha256"])).hex()
            v = self.check(reason, wire(d), public_key=key.public_key().public_bytes_raw())
            self.assertTrue(v["verified_batch_signature"])

    def test_malformed_json_and_partial_documents(self):
        for data in [b"", CEILING + b" " * 8192, b'{"terms":1,"terms":2}', b'{"a":1.0}',
                     b'{"a":NaN}', b"[]", b"{}", b"\xff", b"[" * 3000, CEILING.decode()]:
            self.check("invalid_document", data)
        for field in S["document"]["terms"]:
            d = deepcopy(S["document"])
            del d["terms"][field]
            self.check("invalid_terms", wire(d))
        self.check("invalid_document", wire(dict(S["document"], public_key=S["public_key"])))

    def test_never_convert_currency_or_amount(self):
        for unit in ("usd", "points", "USDC ", [], None):
            d = deepcopy(S["document"])
            d["terms"]["fee_ceiling"]["unit"] = unit
            self.check("unsupported_unit", wire(d))
        for x in [0, True, 0.0, None, "-1", "+0", "٠", "0.000", "00", "0 ", "1e4", [], {}]:
            d = deepcopy(S["document"])
            d["terms"]["fee_ceiling"]["amount"] = x
            value = compare_batch(ZERO, wire(d), **local())
            self.assertEqual(value["action"], "hold")


class QuoteBudget(unittest.TestCase):
    def check(self, rows=None, **changes):
        p = dict(gross_limit_atomic="22100", other_reserved_atomic="0", additional_max_atomic="0")
        r = quote_budget(local()["rows"] if rows is None else rows, **(p | changes))
        for flag in FLAGS:
            self.assertIs(r[flag], False)
        return r

    def test_include_every_atomic_unit(self):
        self.assertEqual(self.check()["reason"], "within_limit")
        self.assertEqual(self.check(gross_limit_atomic="22099")["shortfall_atomic"], "1")
        r = self.check(additional_max_atomic="123", other_reserved_atomic="77")
        self.assertEqual((r["reason"], r["shortfall_atomic"]), ("over_limit", "200"))
        self.assertEqual(self.check(gross_limit_atomic="22104")["headroom_atomic"], "4")

    def test_do_not_subtract_promised_refunds(self):
        for k in ("gross_limit_atomic", "other_reserved_atomic", "additional_max_atomic"):
            for value in ["-10", "0.01", "1x", "1234567890123456789", None, False, 1, "00"]:
                self.assertEqual(self.check(**{k: value})["reason"], "invalid_atomic_amount")
        a, b = local()["rows"]
        self.assertEqual(self.check([a, dict(b, refund_atomic="100")])["action"], "hold")

    def test_bounded_input_and_exact_sum(self):
        rows = [dict(order=digest(i), status_binding=digest(200+i), quoted_atomic="9"*18)
                for i in range(129)]
        self.assertEqual(self.check(rows)["reason"], "invalid_member_set")
        self.assertEqual(self.check([])["action"], "hold")
        self.assertEqual(self.check(rows[:-1])["required_atomic"], str(128*(10**18-1)))
        self.assertEqual(self.check(rows[:-1])["reason"], "over_limit")
        self.assertEqual(self.check([dict(rows[0], quoted_atomic="0")])["reason"], "invalid_member")


if __name__ == "__main__":
    unittest.main()
