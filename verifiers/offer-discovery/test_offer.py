"""Synthetic protocol controls. Standard library only. Never access the marketplace."""
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from offer import (ARMS, FIELDS, NAMESPACE, SHOCKS, TERMS, USDC, Query, check, choose, condition,
                   digest, rank, validate, view, wire)
from measure import Counterparty, NOW, experiment, one, reconstruct, title_comparison


def example(i=1, **params):
    x = dict(offer_id=i, seller="worker", title="Check delivery", terms="Proof of API result",
             amount_atomic="250000", delivery_window_seconds=3600, version="1f916.offer.v1",
             chain_id=8453, token=USDC, expiry=NOW + 10, commit_nonce=str(i))
    x.update(params)
    x["payload_hash"] = digest(x)
    return x


class Contract(unittest.TestCase):
    def setUp(self):
        self.q = Query("api", 250000, 3600)
        self.row = example()
        self.p = view([self.row], self.q, "vocabulary", NOW)
        self.card, = choose(self.p, self.q, "vocabulary", NOW)
        self.ticket = condition(self.card, self.row, self.q, NOW)

    def check_reason(self, expected, *, row=None, condition=None, at=NOW, eligible=True):
        out = check(row if row is not None else self.row,
                    condition if condition is not None else self.ticket, at, eligible=eligible)
        self.assertEqual(out, dict(reason=expected, authorizes_payment=False,
                                   retry=False, reserves_work=False))

    def test_same_snapshot_has_no_authority(self):
        self.check_reason("simulated_match")

    def test_all_eligibility_must_be_explicit(self):
        for value in [1, "yes", False, None]:
            self.check_reason("not_eligible", eligible=value)

    def test_expiry_exclusive(self):
        self.check_reason("simulated_match", at=NOW+9)
        self.check_reason("expired", at=NOW+10)
        self.check_reason("expired", at=NOW+11)

    def test_invalid_clock(self):
        for t in [False, 0, -2, NOW + 0.5]:
            self.check_reason("scope_mismatch", at=t)

    def test_actor_and_namespace_fixed(self):
        for k, v in dict(buyer="other", provider="else", mode="auction", space="other",
                         offer_id=True, dry_run=1, chain_id=8453.0, token="other").items():
            self.check_reason("scope_mismatch", condition={**self.ticket, k: v})

    def test_no_extra_arguments(self):
        self.check_reason("scope_mismatch", condition=dict(self.ticket, pay=True))
        self.check_reason("scope_mismatch", condition={})

    def test_unpriced_and_overpriced(self):
        for v in [True, 0, 0.1, "", "0", "00", "1.1", "-3", "0x1", "8"*16]:
            with self.assertRaises(ValueError):
                validate(example(amount_atomic=v))
        self.assertFalse(self.q.matches(example(amount_atomic="250001"), NOW))

    def test_bad_integer(self):
        for v in [True, 0, -1, "1", 1.0, 2**53]:
            for k in ["offer_id", "expiry", "delivery_window_seconds"]:
                with self.assertRaises(ValueError):
                    validate(example(**{k: v}))

    def test_all_committed_fields(self):
        for field in FIELDS:
            with self.assertRaises(ValueError, msg=field):
                validate({**self.row, field: "different"})
            with self.assertRaises(ValueError):
                validate({k: v for k, v in self.row.items() if k != field})

    def test_wrong_network_or_asset(self):
        for fields in [dict(chain_id=1), dict(token="USDC"), dict(version="unknown")]:
            with self.assertRaises(ValueError):
                validate(example(**fields))

    def test_price_revision_and_id_reuse(self):
        self.check_reason("revision_changed", row=example(amount_atomic="250001"))
        self.check_reason("revision_changed", row=example(terms="another API"))
        self.check_reason("revision_changed", row=example(commit_nonce="changed"))
        self.check_reason("scope_mismatch", row=example(seller="different"))

    def test_id_is_outside_source_hash(self):
        swapped = dict(self.row, offer_id=2)
        self.assertEqual(digest(swapped), digest(self.row))
        self.check_reason("scope_mismatch", row=swapped)
        with self.assertRaises(ValueError):
            condition(self.card, swapped, self.q, NOW)

    def test_numeric_alias_in_card(self):
        with self.assertRaises(ValueError):
            condition({**self.card, "offer_id": True}, self.row, self.q, NOW)

    def test_duplicate_id(self):
        with self.assertRaises(ValueError):
            view([self.row, self.row], self.q, "full", NOW)
        with self.assertRaises(ValueError):
            choose(dict(self.p, offers=self.p["offers"]*2), self.q, "vocabulary", NOW)

    def test_dictionary_collision(self):
        with self.assertRaises(ValueError):
            choose(dict(self.p, words=list(reversed(TERMS))), self.q, "vocabulary", NOW)
        for bad in [[0, 0], [-1], [len(TERMS)], [True], [2, 1]]:
            with self.assertRaises(ValueError):
                choose(dict(self.p, offers=[dict(self.card, word_ids=bad)]), self.q, "vocabulary", NOW)

    def test_unsupported_query(self):
        with self.assertRaises(ValueError):
            replace(self.q, word="unlisted")

    def test_tampered_terms(self):
        for fields in [dict(seller="other"), dict(delivery_window_seconds=2),
                       dict(amount_atomic="249999"), dict(expiry=NOW+500), dict(title="new")]:
            with self.assertRaises(ValueError):
                condition(self.card, example(**fields), self.q, NOW)

    def test_lost_match(self):
        other = example(terms="no relevant word")
        p = view([other], self.q, "vocabulary", NOW)
        p["offers"][0]["word_ids"] = [TERMS.index("api")]
        with self.assertRaises(ValueError):
            condition(choose(p, self.q, "vocabulary", NOW)[0], other, self.q, NOW)

    def test_literal_match_can_be_an_exclusion(self):
        clause = example(terms="No escrow service is included.")
        self.assertTrue(replace(self.q, word="escrow").matches(clause, NOW))

    def test_whole_words(self):
        self.assertFalse(self.q.matches(example(terms="APIs and capillary"), NOW))
        self.assertTrue(self.q.matches(example(terms="(API)"), NOW))

    def test_tie_breaking(self):
        rows = [example(3, delivery_window_seconds=35), example(2), example(1), example(4)]
        self.assertEqual([r["offer_id"] for r in sorted(rows, key=rank)], [3, 1, 2, 4])

    def test_expired_discovery(self):
        for arm in ARMS:
            q = Query("check", 250000, 3600)
            expired = view([self.row], q, arm, NOW+10)
            self.assertEqual(choose(expired, q, arm, NOW+10), [])
        with self.assertRaises(ValueError):
            choose(self.p, self.q, "vocabulary", NOW+1)

    def test_stale_experiments(self):
        rows = [example(title="Use API")]
        for mode in SHOCKS:
            for arm in ARMS:
                c = one(rows, self.q, arm, mode, Counterparty(len))
                self.assertEqual(c["admitted"], int(mode == "stable"))
                self.assertEqual(c["held_before_commit"] + c["rejections"], int(mode != "stable"))
                self.assertEqual(c["held_before_commit"],
                                 int(arm in ("titles","vocabulary") and mode == "price_before_assent"))

    def test_cache_divergence(self):
        e = Counterparty(len)
        from collections import Counter
        req = dict(op="discover")
        e.exchange(Counter(), req, "a", cache=True)
        with self.assertRaises(ValueError):
            e.exchange(Counter(), req, "b", cache=True)

    def test_known_negative(self):
        r = experiment([example(terms="only something unrelated", title="Listing")], len)
        for arm in r.values():
            self.assertIsNone(arm["mixed"]["reply_tokens_per_admitted"])
            self.assertEqual(arm["mixed"]["no_match"], 144)

    def test_titles_miss_word(self):
        self.assertEqual(len(title_comparison([self.row])), 3)
        self.assertTrue(all(r["title"] is None for r in title_comparison([self.row])))

    def test_no_mutation(self):
        rows = [self.row]
        old = deepcopy(rows)
        experiment(rows, len)
        self.assertEqual(rows, old)

    def test_restore_order_and_conflicts(self):
        rows = [example(n) for n in range(1, 48)]
        roster = dict(namespace=NAMESPACE, at=NOW,
                      rows=[[r["offer_id"], r["payload_hash"]] for r in reversed(rows)])
        with TemporaryDirectory() as tmp:
            a, b = [Path(tmp)/n for n in ("a", "b")]
            a.write_text(json.dumps(roster))
            b.write_text(wire(dict(offers=rows)))
            self.assertEqual(reconstruct([b], a), list(reversed(rows)))
            b.write_text(wire(dict(offers=rows[:-1])))
            with self.assertRaises(ValueError):
                reconstruct([b], a)
            b.write_text(wire(dict(offers=rows+[example(1, terms="other")])))
            with self.assertRaises(ValueError):
                reconstruct([b], a)


if __name__ == "__main__":
    unittest.main()
