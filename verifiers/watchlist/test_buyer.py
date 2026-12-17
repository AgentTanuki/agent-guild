"""Offline buyer checks. Run python -m unittest discover -s verifiers/watchlist."""
import base64
import json
import hashlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from sdk import agentguild_buyer as buyer


def encode(x):
    return json.dumps(x, separators=(",", ":")).encode()


def b64(x):
    return base64.urlsafe_b64encode(x).decode().rstrip("=")


def issuer(key):
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    n = int.from_bytes(b"\xed\x01" + key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw), "big")
    result = ""
    while n:
        n, i = divmod(n, 58)
        result = alphabet[i] + result
    return "did:key:z" + result


def packed(x):
    return base64.b64encode(encode(x)).decode()


class FictionalOrder:
    def setUp(self):
        x = json.loads(Path(__file__).with_name("local-example.json").read_bytes())
        self.assertIs(x["synthetic"], True)
        self.now = datetime.fromisoformat(x["clock"])
        self.pair = self.now, self.now
        self.final = self.now + timedelta(seconds=1)
        self.raw = encode(x["export"])
        self.plan = dict(x["pins"], order_sha256=hashlib.sha256(b"example/1").hexdigest(),
                         pay_to="0x" + "12" * 20, max_atomic=50000, max_age_seconds=95 * 3600)
        self.key = Ed25519PrivateKey.generate()
        self.order = dict(self.plan, issuer=issuer(self.key))
        self.sample = dict(
            count=2, coverage={"flagged_count": 2}, preview="/flags/preview", threshold="0.4",
            availability="available", preview_cost_credits=0, watchlist_id=self.order["watchlist_id"],
            version=self.plan["version"], evidence_url="/flags/evidence?version=" + self.plan["version"],
            evidence_age=dict(window="1d", checked_at=(self.now - timedelta(seconds=1)).isoformat(),
                              max_age_seconds=86400, subjects=2, within_age_limit=2, older_than_limit=0,
                              all_subjects_recent=True, future=0, invalid_date=0, undated=0))
        self.quote = self.challenged()
        self.saved = buyer.receipt(self.plan, raw=self.raw, observed=self.pair)

    def challenged(self, *, amount="50000", payee=None, seconds=240, change=None, sign_key=None):
        url = buyer.ORIGIN + self.sample["evidence_url"]
        terms = dict(scheme="exact", network=buyer.NETWORK, asset=buyer.USDC,
                     amount=amount, payTo=payee or self.order["pay_to"])
        fields = dict(terms, version=1, validUntil=int(self.now.timestamp()) + seconds, resourceUrl=url)
        if change:
            fields.update(change)
        kid = "did:web:agent-guild-5d5r.onrender.com#" + self.order["issuer"][8:]
        msg = b64(encode({"alg": "EdDSA", "kid": kid})) + "." + b64(encode(fields))
        jws = msg + "." + b64((sign_key or self.key).sign(msg.encode()))
        entry = dict(terms, extra={"name": "USD Coin", "version": "2"}, maxTimeoutSeconds=300)
        args = {"type": "http", "method": "GET", "queryParams": {"version": self.order["version"]}}
        return {"x402Version": 2, "resource": {"url": url}, "accepts": [entry], "extensions": {
            "bazaar": {"info": {"input": args}},
            "offer-receipt": {"info": {"offers": [{"format": "jws", "acceptIndex": 0, "signature": jws}]}}
        }}


class PolicyTests(FictionalOrder, unittest.TestCase):
    def screen(self, *, policy=None, **kwargs):
        options = dict(preview=encode(self.sample), prior="never_attempted", clock=self.pair,
                       payment_required=packed(self.quote))
        v = buyer.screen(self.order if policy is None else policy, **dict(options, **kwargs))
        for k in ("authorizes_payment", "authorizes_replay", "establishes_safety"):
            self.assertIs(v[k], False)
        return v

    def review(self, **kwargs):
        options = dict(policy=self.plan, raw=self.raw, saved=self.saved, clock=self.pair,
                       expected_receipt_id=buyer.receipt_id(self.saved))
        v = buyer.review(**dict(options, **kwargs))
        for k in ("authorizes_payment", "authorizes_replay", "establishes_safety"):
            self.assertIs(v[k], False)
        return v

    def test_screen_without_a_wallet(self):
        self.assertEqual(self.screen(payment_required=None)["reason"], "need_current_offer")
        v = self.screen()
        self.assertEqual(v["state"], "review_only")
        self.assertEqual(v["atomic_usdc"], 50000)
        self.assertEqual(v["policy_sha256"], buyer.receipt(self.order, raw=b"future", observed=self.pair)["policy_sha256"])
        self.assertNotIn(self.order["pay_to"], str(v))

    def test_fresh_signature_for_the_wrong_recipient_stops(self):
        moved = self.challenged(payee="0x" + "43" * 20)
        self.assertEqual(self.screen(payment_required=packed(moved))["reason"], "different_recipient")

    def test_budget_is_atomic(self):
        for n in (0, 1, 49999):
            self.assertEqual(self.screen(policy=dict(self.order, max_atomic=n))["reason"], "over_budget")
        self.assertEqual(self.screen(payment_required=packed(self.challenged(amount="50001")))["reason"], "over_budget")
        for n in ("050000", "+1", "0", 50000, "50_000", "1.0", "١", True, "9" * 17):
            self.assertEqual(self.screen(payment_required=packed(self.challenged(amount=n)))["state"], "hold")

    def test_unknown_attempt_and_no_offer_for_stale_subjects(self):
        with patch.object(buyer, "_offer", side_effect=AssertionError("should stop locally")):
            for prior in (None, False, "", "unknown", "issued", "completed", "never_attempted "):
                self.assertEqual(self.screen(prior=prior)["reason"], "reconcile_first")
            self.sample["evidence_age"].update(window="7d", max_age_seconds=604800,
                within_age_limit=1, older_than_limit=1, all_subjects_recent=False)
            self.assertEqual(self.screen()["reason"], "evidence_too_old")

    def test_no_extrapolation(self):
        age = self.sample["evidence_age"]
        age.update(within_age_limit=1, older_than_limit=1, all_subjects_recent=False)
        self.assertEqual(self.screen()["reason"], "insufficient_age_bound")
        age.update(within_age_limit=2, older_than_limit=0, all_subjects_recent=True)
        tight = dict(self.order, max_age_seconds=86400)
        self.assertEqual(self.screen(policy=tight)["reason"], "insufficient_age_bound")
        age.update(checked_at=self.now.isoformat())
        self.assertEqual(self.screen(policy=tight)["state"], "review_only")
        self.assertEqual(self.screen(policy=tight, clock=(self.now, self.final))["state"], "hold")
        age.update(window="7d", max_age_seconds=604800)
        self.assertEqual(self.screen()["reason"], "insufficient_age_bound")

    def test_malformed_preview(self):
        for change in (dict(version="changed"), dict(watchlist_id="none"), dict(count=True),
                       dict(coverage={}), dict(preview_cost_credits=False), dict(preview_cost_credits=1),
                       dict(availability="unavailable"), dict(count=0), dict(evidence_url="/flags"),
                       dict(threshold="0.40"), dict(preview="/other"), dict(evidence_age=None)):
            self.assertEqual(self.screen(preview=encode(dict(self.sample, **change)))["state"], "hold")
        for change in (dict(window="30d"), dict(subjects=7), dict(max_age_seconds=1),
                       dict(older_than_limit=-1), dict(all_subjects_recent=1), dict(within_age_limit=1),
                       dict(checked_at=self.final.isoformat()), dict(checked_at=(self.now-timedelta(days=1)).isoformat()),
                       dict(undated=1, within_age_limit=1), dict(future=1, within_age_limit=1)):
            q = dict(self.sample, evidence_age=dict(self.sample["evidence_age"], **change))
            self.assertEqual(self.screen(preview=encode(q))["state"], "hold")

    def test_exact_signature_and_offer_binding(self):
        for changed in (dict(network="eip155:84532"), dict(asset="USDC"), dict(resourceUrl="https://example.org"),
                        dict(validUntil=True), dict(version=True), dict(amount="1"), dict(scheme="other")):
            self.assertEqual(self.screen(payment_required=packed(self.challenged(change=changed)))["state"], "hold")
        self.assertEqual(self.screen(payment_required=packed(self.challenged(sign_key=Ed25519PrivateKey.generate())))["state"], "hold")
        for seconds in (0, -1, 302):
            self.assertEqual(self.screen(payment_required=packed(self.challenged(seconds=seconds)))["reason"], "offer_clock")
        short = packed(self.challenged(seconds=1))
        self.assertEqual(self.screen(payment_required=short)["state"], "review_only")
        self.assertEqual(self.screen(payment_required=short, clock=(self.now,self.final))["reason"], "offer_clock")

    def test_unsigned_fields(self):
        def change(q, key):
            if key == 0:
                q["accepts"].append(q["accepts"][0])
            if key == 1:
                q["extensions"]["bazaar"]["info"]["input"]["method"] = "POST"
            if key == 2:
                q["extensions"]["offer-receipt"]["info"]["offers"][0]["acceptIndex"] = False
            if key == 3:
                q["resource"]["url"] += "#extra"
            if key == 4:
                q["accepts"][0]["extra"]["name"] = "USDC"
            if key == 5:
                q["accepts"][0]["amount"] = "1"
            if key == 6:
                q["extensions"]["offer-receipt"]["info"]["offers"][0]["signature"] += "="
        for i in range(7):
            q = self.challenged()
            change(q, i)
            self.assertEqual(self.screen(payment_required=packed(q))["state"], "hold")

    def test_no_ambiguous_encoding(self):
        for v in ("", b"[]", b"", b'{"n":0,"n":1}', b'{"age":NaN}', b"\xff", b"{}"*50000,
                  b"["*3500+b"]"*3500, b'{"unexpected":0.1}'):
            self.assertEqual(self.screen(preview=v)["state"], "hold")
        for v in (None, 1, packed(self.quote)+"=", "%", "!"*200000, "AAAA",
                  base64.b64encode(b'{"v":0,"v":1}').decode()):
            self.assertEqual(self.screen(payment_required=v)["state"], "hold")

    def test_policy_and_clock_fail_closed(self):
        for change in (dict(max_atomic=True), dict(max_atomic=0.05), dict(max_age_seconds=None),
                       dict(pay_to="0x"+"0"*40), dict(pay_to=""), dict(version="abc"), dict(order_sha256=""),
                       dict(issuer="did:key:z"+"1"*46), dict(max_age_seconds=-1), dict(unexpected="id")):
            self.assertEqual(self.screen(policy=dict(self.order, **change))["state"], "hold")
        for clock in (None, (), (self.final,self.now), (self.now.replace(tzinfo=None),self.now), (1,1)):
            self.assertEqual(self.screen(clock=clock)["state"], "hold")
            self.assertEqual(self.review(clock=clock)["state"], "hold")

    def test_same_export_two_times(self):
        self.assertEqual(self.review()["state"], "review_only")
        result = self.review(clock=(self.final,self.final))
        self.assertEqual(result["reason"], "hold_current_use")
        self.assertEqual(result["at_observation"], "condition_met")
        self.assertEqual(result["at_use"], "age_condition_unmet")
        self.assertEqual(self.review(clock=(self.now,self.final))["at_use"], "age_condition_unmet")

    def test_boundaries_of_delivery(self):
        behind = self.now - timedelta(seconds=1)
        saved = buyer.receipt(self.plan, raw=self.raw, observed=(behind,self.now))
        self.assertEqual(self.review(saved=saved, expected_receipt_id=buyer.receipt_id(saved))["state"], "review_only")
        saved = buyer.receipt(self.plan, raw=self.raw, observed=(self.now,self.final))
        self.assertEqual(self.review(saved=saved, expected_receipt_id=buyer.receipt_id(saved),
                                     clock=(self.final,self.final))["reason"], "hold_delivery")
        self.assertEqual(self.review(clock=(behind,self.now))["at_use"], "clock_or_binding_uncertain")
        expired = self.now + timedelta(hours=23)
        self.assertEqual(self.review(clock=(expired,expired))["at_use"], "outside_export_window")

    def test_buyer_record_is_indispensable(self):
        for saved in (None, {}, dict(self.saved, extra=1), dict(self.saved, policy_sha256="2"*64),
                      dict(self.saved, latest=""), dict(self.saved, export_sha256="2"*64)):
            self.assertEqual(self.review(saved=saved)["reason"], "unbound_receipt")
        for change in (dict(max_age_seconds=31536000), dict(max_atomic=1000000),
                       dict(order_sha256="e"*64), dict(pay_to="0x"+"fe"*20)):
            self.assertEqual(self.review(policy=dict(self.plan, **change))["reason"], "unbound_receipt")
        self.assertEqual(self.review(raw=self.raw+b" ")["reason"], "unbound_receipt")
        # Even replacing a local observation cannot give a forged signature validity.
        x = json.loads(self.raw)
        x["document"]["context"][0]["latest_included_at"] = self.now.isoformat()
        altered = encode(x)
        replacement = buyer.receipt(self.plan, raw=altered, observed=self.pair)
        self.assertEqual(self.review(raw=altered, saved=replacement,
                                     expected_receipt_id=buyer.receipt_id(replacement))["at_observation"], "unverified_export")

    def test_replacement_can_check_a_prior_timestamp(self):
        t = self.now - timedelta(seconds=1)
        changed = buyer.receipt(self.plan, raw=self.raw, observed=(t,t))
        self.assertEqual(self.review(saved=changed)["reason"], "unbound_receipt")
        for v in (None, "", "0"*64, "abc", 0, []):
            self.assertEqual(self.review(expected_receipt_id=v)["reason"], "unbound_receipt")
        reordered = dict(reversed(list(self.saved.items())))
        self.assertEqual(self.review(saved=reordered)["state"], "review_only")

    def test_ledger_is_an_external_trust_boundary(self):
        # A jointly rewritten local record and buyer plan can make a different
        # statement. The application must retain the original out of band.
        relaxed = dict(self.plan, max_age_seconds=96*3600)
        rewritten = buyer.receipt(relaxed, raw=self.raw, observed=self.pair)
        self.assertEqual(self.review(policy=relaxed, saved=rewritten)["reason"], "unbound_receipt")
        self.assertEqual(self.review(policy=relaxed, saved=rewritten, expected_receipt_id=buyer.receipt_id(rewritten),
                                    clock=(self.final,self.final))["state"], "review_only")
        self.assertEqual(self.review(saved=rewritten,clock=(self.final,self.final))["reason"], "unbound_receipt")


if __name__ == "__main__":
    unittest.main()
