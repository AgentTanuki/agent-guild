"""Fail if the two historical price samples are substituted or recounted."""
import json
import unittest
from cryptography.exceptions import InvalidSignature
from verifiers.watchlist.historical import compare, PATH, ISSUER, PAYEE, NETWORK, USDC


class HistoryTests(unittest.TestCase):
    def test_public_sample_summary(self):
        contract = json.loads(PATH.with_name("buyer-contract.json").read_bytes())
        samples = contract["seller_samples"]
        self.assertEqual((samples["network"], samples["asset"], samples["pay_to"]), (NETWORK, USDC, PAYEE))
        verdict = compare(PATH.read_bytes(), ISSUER)
        self.assertEqual({r["product"] for r in samples["routes"]}, set(verdict["historical"]))
        for route in samples["routes"]:
            record = verdict["historical"][route["product"]]
            self.assertEqual(record["atomic_usdc"], [int(route["atomic_usdc"])] * 2)
            self.assertEqual([t[:10] for t in record["observed"]], samples["payee_review"]["dates_utc"])
            self.assertEqual(record["same_payee"], not samples["payee_review"]["changed_between_samples"])
        self.assertFalse(samples["payee_review"]["continuous"])
        self.assertEqual(contract["local_check"]["authorized_actions"], [])

    def test_two_distinct_expired_quotes_per_route(self):
        result = compare(PATH.read_bytes(), ISSUER)
        self.assertFalse(result["authorizes_payment"] or result["authorizes_replay"] or result["continuous_history"])
        for role, amount in (("basic", 5000), ("signed", 50000)):
            summary = result["historical"][role]
            self.assertEqual(summary["atomic_usdc"], [amount, amount])
            self.assertTrue(summary["matches_pinned_payee"] and summary["same_payee"])

    def test_same_quote_twice(self):
        x = json.loads(PATH.read_bytes())
        x["samples"][2] = x["samples"][0]
        with self.assertRaises(ValueError):
            compare(json.dumps(x).encode(), ISSUER)

    def test_changed_signature(self):
        x = json.loads(PATH.read_bytes())
        sample = x["samples"][0]
        content, signature = sample["seller_offer_jws"].rsplit(".", 1)
        sample["seller_offer_jws"] = content + "." + ("B" if signature[0] == "A" else "A") + signature[1:]
        with self.assertRaises(InvalidSignature):
            compare(json.dumps(x).encode(), ISSUER)
