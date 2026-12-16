"""Boundary checks for the synthetic two-read prepaid profile."""
from copy import deepcopy
import unittest

from prepaid_example import (Ed25519PrivateKey, HERE, START, audit, build, check, digest,
                             envelope, pack, parse, pins, screen, _domain)
from agentguild_status_terms import catalogue


class TestCreditReceipt(unittest.TestCase):
    def setUp(self):
        self.key = Ed25519PrivateKey.generate()
        self.doc = build(self.key, "free_same_revision")
        self.policy = self.doc["policy"]["fields"]
        self.first, self.second = [x["fields"] for x in self.doc["receipts"]]
        self.pub = self.key.public_key().public_bytes_raw()
        self.options = pins(self.pub, self.first["policy_sha256"])
        self.card = {k: self.policy[k] for k in ("status_fee", "status_idempotent")}

    def resign(self):
        self.doc["policy"] = envelope(self.key, "policy", self.policy)
        pin = digest(_domain("policy", self.policy))
        self.options["policy_sha256"] = pin
        for i, row in enumerate([self.first, self.second]):
            row["policy_sha256"] = pin
            self.doc["receipts"][i] = envelope(self.key, "receipt", row)

    def verify(self, raw=..., **changes):
        out = audit(pack(self.doc) if raw is ... else raw, **{**self.options, **changes})
        for k in ("authorizes_read", "authorizes_payment", "authorizes_replay",
                  "delivery_proven", "verifies_actual_balance"):
            self.assertIs(out[k], False)
        return out

    def held(self, raw=..., **changes):
        self.assertEqual(self.verify(raw, **changes)["state"], "hold")

    def test_samples(self):
        out = check()
        for k, debits, end in (("free", [1, 0], 2), ("priced", [1, 1], 1)):
            self.assertEqual(out[k]["credits_debited"], debits)
            self.assertEqual(out[k]["balance_after"], end)
        self.assertEqual(out["unknown"]["status_fee"], "unknown")

    def test_free_repeat_with_room_in_cap_is_still_free(self):
        self.second["cap_credits"] = 9
        self.options["reads"][1][1] = 9
        self.resign()
        self.assertEqual(self.verify()["credits_debited"], [1, 0])

    def test_debit_must_fit_local_cap_even_with_matching_terms_and_signature(self):
        self.policy["status_fee"]["terminal_repeat"] = "charged_each_read"
        self.second.update(credits_debited=1, balance_after=1)
        self.resign()
        self.held()
        self.second["cap_credits"] = 1
        self.resign()
        self.held()
        self.options["reads"][1][1] = 1
        self.assertEqual(self.verify()["balance_after"], 1)

    def test_overdraft_and_double_debit(self):
        self.options["starting_balance"] = 0
        self.first.update(balance_before=0, balance_after=-1)
        self.second.update(balance_before=-1, balance_after=-1)
        self.resign()
        self.held()
        self.setUp()
        self.second.update(cap_credits=1, credits_debited=1, balance_after=1)
        self.options["reads"][1][1] = 1
        self.resign()
        self.held()

    def test_signed_unacceptable_policies(self):
        for k, value in (("v", True), ("v", 2), ("expires_at", START+11),
                         ("starts_at", START+11), ("terminal_immutable", 1),
                         ("status_idempotent", False), ("access", "public"),
                         ("key", "settlement_id"), ("method", "POST"),
                         ("ledger_sha256", "a"*64), ("binding_sha256", "0"*64)):
            with self.subTest(k=k):
                prior = self.policy[k]
                self.policy[k] = value
                self.resign()
                self.held()
                self.policy[k] = prior

    def test_unsupported_or_unknown_fees(self):
        fee = self.policy["status_fee"]
        for k, value in (("unit", "USDC"), ("credits_per_read", True),
                         ("credits_per_read", 0), ("credits_per_read", 2**53),
                         ("after_expiry", "free"), ("other_charges", "possible"),
                         ("terminal_repeat", "maybe")):
            prior = fee[k]
            fee[k] = value
            self.resign()
            self.held()
            self.assertEqual(screen(self.card)["action"], "hold")
            fee[k] = prior

    def test_signed_wrong_receipt(self):
        for k, value in (("state", "pending"), ("sequence", 43), ("sequence", 41),
                         ("at", START+9), ("at", START+60), ("balance_before", 3),
                         ("balance_after", 1), ("credits_debited", False),
                         ("cap_credits", True), ("read_sha256", self.first["read_sha256"]),
                         ("terminal_sha256", "f"*64), ("policy_sha256", "f"*64)):
            row = {**self.second, k: value}
            self.doc["receipts"][1] = envelope(self.key, "receipt", row)
            self.held()

    def test_every_field_required(self):
        for fields in [self.policy, self.policy["status_fee"], self.first, self.second]:
            for k in list(fields):
                prior = fields.pop(k)
                self.held()
                fields[k] = prior
        self.policy["fee_atomic"] = "0"
        self.resign()
        self.held()

    def test_missing_swapped_or_replayed_receipt(self):
        r = self.doc["receipts"]
        for records in ([], [r[1]], [r[0]], r[::-1], [r[0], r[0]], r+r):
            self.held(pack({**self.doc, "receipts": records}))
        self.second["read_sha256"] = self.first["read_sha256"]
        self.options["reads"][1][0] = self.first["read_sha256"]
        self.resign()
        self.held()

    def test_local_records_override_seller(self):
        for k, v in (("starting_balance", 4), ("prior_sequence", 39),
                     ("public_key", bytes(32)), ("terminal_bytes", b"changed"),
                     ("binding_sha256", "f"*64), ("policy_sha256", "f"*64),
                     ("ledger_sha256", "f"*64), ("reads", None)):
            self.held(**{k: v})
        for i in (0, 1):
            ids = deepcopy(self.options["reads"])
            ids[i][0] = "c"*64
            self.held(reads=ids)

    def test_no_silent_input_conversion(self):
        raw = pack(self.doc)
        for bad in (None, raw.decode(), raw+b" "*8192, b"\xff",
                    b'{"receipts":[],'+raw[1:], raw.replace(b'"v":1', b'"v":1.0')):
            self.held(bad)
        self.first["balance_before"] = 4
        self.held()

    def test_signer_must_match_each_envelope(self):
        for rec in [self.doc["policy"], *self.doc["receipts"]]:
            keep = rec["signature"]
            rec["signature"] = "0"*128
            self.held()
            rec["signature"] = keep

    def test_required_or_unknown(self):
        self.assertEqual(screen(self.card)["action"], "verify_debit_terms_locally")
        for key in self.card:
            item = screen({k: v for k, v in self.card.items() if k != key})
            self.assertEqual(item[key], "unknown")
            self.assertEqual(item["action"], "hold")
        for val in (1, False, "true", None):
            self.assertEqual(screen({**self.card, "status_idempotent": val})["action"], "hold")

    def test_conflicting_quotes(self):
        legacy = parse((HERE / "sample.json").read_bytes())["example"]["status_read"]
        self.assertTrue(catalogue(dict(status_read=legacy))["advertises_zero"])
        mixed = {**self.card, "status_read": legacy}
        self.assertFalse(catalogue(mixed)["advertises_zero"])
        self.assertEqual(screen(mixed)["action"], "hold")
        self.assertEqual(screen({**self.card, "fee_atomic": "0"})["action"], "hold")


if __name__ == "__main__":
    unittest.main()
