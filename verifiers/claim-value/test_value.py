import json
import random
import unittest
from copy import deepcopy
from pathlib import Path

from example import case, digest, encode, policy, sample, tool


class ClaimValueChecks(unittest.TestCase):
    def setUp(self):
        self.prior, self.q, self.a = sample()
        self.limits = policy()
        self.cfg = dict(expected=self.prior, now=1800000000, max_age=45, free_lamports="0")

    def safe(self, result):
        self.assertTrue(all(result.get(name) is False for name in tool.NO))
        return result

    def preview(self, quote=None, **kw):
        return self.safe(tool.preview(encode(self.q) if quote is None else quote, encode(self.limits),
                                      **{**self.cfg, **kw}))

    def settled(self, value=None, **kw):
        v = encode(self.a if value is None else value)
        return self.safe(tool.reconcile(v, v, **{"expected": self.prior, **kw}))

    @staticmethod
    def record(name, sponsor=True):
        expected, _, view = sample(sponsor, name=name)
        return dict(left=encode(view), right=encode(view), expected=expected, prior_terms=None)

    def test_exact_examples(self):
        expected = json.loads((Path(__file__).parent / "examples.json").read_bytes())
        self.assertEqual(expected, dict(synthetic_only=True, provider=case(True), worker=case(False)))

    def test_usdc_and_lamports_separately(self):
        self.assertEqual(self.preview()["reasons"], ["below_usdc_floor"])
        self.assertEqual(self.preview()["projected_free_lamports"], "429600")
        self.limits["min_retained_usdc"] = "300000"
        self.limits["min_free_lamports"] = "429600"
        self.assertEqual(self.preview()["state"], "within_reported_limits")
        self.limits["min_free_lamports"] = "429601"
        self.limits["max_deduct_usdc"] = "149999"
        self.assertEqual(self.preview()["reasons"], ["deduction_limit", "native_shortfall"])

    def test_worker_fee_separate(self):
        a = case(False)
        args = dict(a["local"], free_lamports="630149")
        p = dict(self.limits, max_worker_fee_lamports="9999", max_deposit_lamports="520149")
        r = tool.preview(encode(a["quote"]), encode(p), **args)
        self.assertEqual(r["reasons"], ["fee_limit", "deposit_limit", "native_shortfall"])
        self.assertEqual(self.safe(r)["free_delta_lamports"], "-530150")
        self.assertEqual(a["replay"]["worker_fee_lamports"], "10000")

    def test_exact_age_and_expiry(self):
        self.assertEqual(self.preview(now=1800000044)["recheck_before"], "1800000045")
        for n, age in ((1800000045, 45), (1800000060, 70), (1799999999, 10)):
            self.assertEqual(self.preview(now=n, max_age=age)["reason"], "refresh")
        for num in (-1, True, 0, 3601, 0.01, "10"):
            self.assertEqual(self.preview(max_age=num)["reason"], "clock")
        self.assertEqual(self.preview(now=True)["reason"], "clock")

    def test_large_u64(self):
        self.assertEqual(self.preview(free_lamports=str(tool.MAX))["reason"], "overflow")
        self.q["terms"]["receipt_lamports"] = str(tool.MAX)
        self.assertEqual(self.preview()["reason"], "native_breakdown")

    def test_asset_binding(self):
        for k in ("profile", "mint", "genesis", "claim"):
            q = deepcopy(self.q)
            q["terms"][k] = digest("other")
            self.assertEqual(self.preview(encode(q))["state"], "hold")
        self.assertEqual(self.preview(expected={**self.prior, "gross_usdc": "1"})["reason"], "wrong_award")
        self.assertEqual(self.settled(expected={**self.prior, "claim": digest("X")})["reason"], "wrong_claim")

    def test_missing_is_not_free(self):
        for doc, fn in ((self.q, lambda v: self.preview(encode(v))), (self.a, self.settled)):
            for k in doc:
                self.assertEqual(fn({key: doc[key] for key in doc if key != k})["state"], "hold")
            for k in doc["terms"]:
                other = deepcopy(doc)
                del other["terms"][k]
                self.assertEqual(fn(other)["state"], "hold")

    def test_every_balance_required_on_both_sides(self):
        for sponsor in [False, True]:
            self.prior, _, a = sample(sponsor)
            for when in ("before", "after"):
                for k in a[when]:
                    with self.subTest(sponsor=sponsor, when=when, k=k):
                        doc = deepcopy(a)
                        doc[when][k] = str(1 + int(doc[when][k]))
                        self.assertEqual(self.settled(doc)["state"], "hold")
                        del doc[when][k]
                        self.assertEqual(self.settled(doc)["state"], "hold")

    def test_independent_observations_required(self):
        x = deepcopy(self.a)
        x["receipt"] = digest("different")
        self.assertEqual(tool.reconcile(encode(self.a), encode(x), expected=self.prior)["reason"],
                         "views_disagree")
        self.assertEqual(tool.reconcile(encode(self.a), None, expected=self.prior)["state"], "hold")

    def test_json_rejected_without_echo(self):
        for blob in (b"{}", b"\xff", b"[]", b"{", b'{"a":null,"a":null}', b"NaN",
                     b"["*2000+b"]"*2000, b" " * 16385, b'{"caller_private_key":"keep_private"}'):
            result = self.preview(blob)
            self.assertEqual(result["state"], "hold")
            self.assertNotIn("private", str(result))

    def test_reject_non_canonical_amounts(self):
        for value in ("01", "-0", " 1", "٠", "1.0", "9"*21, str(tool.MAX+1), None,
                      15, 1.5, True, False, [1], {}):
            a = deepcopy(self.a)
            a["terms"]["deduct_usdc"] = value
            self.assertEqual(self.settled(a)["state"], "hold")

    def test_no_hidden_conversion(self):
        for extra in ({"fee_payer": "worker"}, {"retained_usdc": "450000"},
                      {"deduct_usdc": "0", "retained_usdc": "450000"},
                      {"deduct_usdc": "450000", "retained_usdc": "0"},
                      {"top_up_lamports": "0"}, {"unit_price": "0"}):
            q = deepcopy(self.q)
            q["terms"].update(extra)
            self.assertEqual(self.preview(encode(q))["state"], "hold")

    def test_costly_quote_without_balance(self):
        a = case(False)
        r = tool.preview(encode(a["quote"]), encode(policy()), **dict(a["local"], free_lamports="0"))
        self.assertEqual(self.safe(r)["reasons"], ["native_shortfall"])

    def test_prior_terms_change(self):
        pin = self.preview()["terms_sha256"]
        self.assertTrue(self.settled(prior_terms=pin)["terms_compared"])
        a = sample(deduct=149990)[-1]
        self.assertEqual(self.settled(a, prior_terms=pin)["reason"], "changed_terms")
        self.assertFalse(self.settled(a)["terms_compared"])

    def test_reordering_does_not_change_terms(self):
        q = deepcopy(self.q)
        q["terms"] = dict(reversed(list(self.q["terms"].items())))
        self.assertEqual(self.preview(encode(q)), self.preview())

    def test_duplicate_identity_and_duplicate_receipt(self):
        a, b = self.record("one"), self.record("two")
        self.assertEqual(tool.batch([a, a])["reason"], "duplicate_claim")
        edited = {**json.loads(b["left"]), "terms": json.loads(a["left"])["terms"]}
        update = dict(a, left=encode(edited), right=encode(edited))
        self.assertEqual(tool.batch([a, update])["reason"], "duplicate_claim")
        self.assertEqual(tool.batch([b, update])["reason"], "duplicate_receipt")

    def test_invalid_one_holds_complete_batch(self):
        a, b = self.record("a"), self.record("b")
        for r in ([], [a]*33, [a, dict(b, left=b"")], [a, None]):
            out = self.safe(tool.batch(r))
            self.assertEqual(out["state"], "hold")
            self.assertNotIn("totals", out)

    def test_order_independent_batch(self):
        r = [self.record(str(i), i % 2 == 0) for i in range(32)]
        value = self.safe(tool.batch(r))
        self.assertEqual(value["totals"]["retained_usdc"], str(16*610000))
        self.assertEqual(value["totals"]["free_delta_lamports"], str(16*(429600-530150)))
        self.assertEqual(value["prior_terms_compared"], 0)
        random.Random(42).shuffle(r)
        self.assertEqual(tool.batch(r), value)

    def test_one_unit_shortfalls(self):
        rand = random.Random(304)
        for _ in range(512):
            gross = rand.randint(2, 10000000)
            deduction = rand.randint(1, gross-1)
            self.prior, self.q, self.a = sample(gross=gross, deduct=deduction)
            self.cfg["expected"] = self.prior
            self.limits.update(min_retained_usdc=str(gross-deduction), max_deduct_usdc=str(deduction))
            self.assertEqual(self.preview()["state"], "within_reported_limits")
            self.assertEqual(self.settled()["retained_usdc"], str(gross-deduction))
            self.limits["max_deduct_usdc"] = str(deduction-1)
            self.assertEqual(self.preview()["reasons"], ["deduction_limit"])
            self.limits.update(min_retained_usdc=str(gross-deduction+1), max_deduct_usdc=str(deduction))
            self.assertEqual(self.preview()["reasons"], ["below_usdc_floor"])


if __name__ == "__main__":
    unittest.main()
