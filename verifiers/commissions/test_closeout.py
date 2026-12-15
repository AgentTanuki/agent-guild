"""One invented verifier receipt, no workers paid on the visible rail."""
import unittest

from closeout import Incomplete, ZERO, encode, screen


def sample():
    token = "0x" + "f"*40
    row = dict(listing_id=7, row="listing-7", created_at=1000, expiry=15, open=False, state="expired",
               thread_mod_state=None, settlement_mode="requester", settlement_version=2, awards=0,
               award_states={}, submissions=93, worker_bindings=2, verifier_bindings=1,
               worker_receipts=0, verifier_receipts=1, liability_scope="v2_ledger",
               economics=dict(dict.fromkeys(ZERO, "0"), max_awards=1, settlement_version=2,
                              awarded_slots_used=0, available_award_capacity=0),
               asset=dict(chain_id=8453, token=token), observed_payments=None,
               award_receipt_reconciliation=dict(state="receipts-outside-award-ledger",
                                                 receipts_outside_award_ledger=1),
               receipted_paid_atomic_by_asset={"8453:"+token: "1"})
    return dict(now=16000, listings=[row],
                totals=dict(listings=1, open=0, v2_listings=1, awards=0, submissions=93, bindings=3, receipts=1))


class Closeout(unittest.TestCase):
    def setUp(self):
        self.data = sample()
        self.row = self.data["listings"][0]

    def study(self):
        return screen(encode(self.data))

    def error(self):
        with self.assertRaises(Incomplete):
            self.study()

    def test_one_verifier(self):
        r = self.study()
        self.assertEqual((r["with_worker_receipts"], r["with_verifier_receipts"]), (0, 1))
        self.assertIsNone(r["rows"][0]["observed_transfers"])
        self.assertTrue(r["rows"][0]["payment_evidence_listed"])
        self.assertFalse(r["replay_authorized"])

    def test_unknown_is_not_zero(self):
        self.row["observed_payments"] = 0
        self.assertEqual(self.study()["no_observation_count"], 0)

    def test_decision_not_inferred(self):
        self.assertEqual(self.study()["rows"][0]["decision_reason"], "not_in_this_view")

    def test_clock_edge(self):
        self.data["now"] = 15000
        self.error()

    def test_reserved_capacity(self):
        self.row["economics"]["available_award_capacity"] = 1
        self.error()

    def test_new_award_outside_sample(self):
        self.row["awards"] = self.data["totals"]["awards"] = 1
        self.assertEqual(self.study()["expired_without_award"], 0)

    def test_payment_claim_not_zero(self):
        self.row["economics"]["amount_paid_atomic"] = "1"
        self.error()

    def test_receipt_omitted(self):
        self.row["receipted_paid_atomic_by_asset"].clear()
        self.error()

    def test_missing_aggregate(self):
        self.data["totals"].pop("v2_listings")
        self.error()

    def test_empty_page(self):
        self.data["listings"] = []
        self.error()

    def test_repeated_id(self):
        self.data["listings"].append(self.row)
        self.data["totals"]["listings"] = 2
        self.error()

    def test_repeated_key(self):
        with self.assertRaises(Incomplete):
            screen(encode(self.data).replace(b'{"now":', b'{"now":0,"now":'))

    def test_changed_role(self):
        self.row["verifier_receipts"] = False
        self.error()

    def test_ambiguous_amount(self):
        self.row["receipted_paid_atomic_by_asset"] = {"unknown": "1"}
        self.error()

    def test_schema_change(self):
        self.row["settlement_version"] = 3
        self.error()


if __name__ == "__main__":
    unittest.main()
