"""Check the examples, partial observations and an independent SQL count."""
from contextlib import closing
from dataclasses import replace
from itertools import permutations, product
import sqlite3
import unittest

from cases import A, LATER_MISS, MISS, PAIRS, RETURN, example, review, row


class Assignments(unittest.TestCase):
    def test_counts(self):
        self.assertEqual(example()["accepted_units"], [1, 2, 1, 2, 2, None, None])

    def test_dated_results(self):
        self.assertEqual(example()["states"], [
            [1, "unknown", [149]], [1, "verified", [149]], [1, "verified", [149, 155]]])

    def test_order_does_not_pick_the_winner(self):
        for trail in permutations((A, MISS, RETURN, LATER_MISS)):
            seen = review(trail)
            self.assertEqual(seen["accepted_units"], 1)
            g, = seen["groups"]
            self.assertEqual(g["delivery"], "verified")
            self.assertEqual(g["observations"], trail)

    def test_all_observations_retained(self):
        self.assertEqual(review([A] * 4096)["groups"][0]["observations"], (A,) * 4096)

    def test_no_claim_from_delivery(self):
        self.assertEqual(review([RETURN])["accepted_units"], 0)
        self.assertEqual(review([RETURN])["groups"][0]["delivery"], "verified")

    def test_miss_records_no_acceptance(self):
        group, = review([MISS])["groups"]
        self.assertIs(group["accepted"], False)
        self.assertEqual(group["delivery"], "unknown")

    def test_unbound_is_not_joined_even_when_everything_else_matches(self):
        seen = review([A, replace(RETURN, assignment=None)])
        self.assertEqual(seen["accepted_units"], 1)
        self.assertEqual(seen["groups"][0]["delivery"], "unknown")
        self.assertEqual(len(seen["unbound"]), 1)

    def test_one_unbound_acceptance_holds_total(self):
        seen = review([A, row(None), row("B")])
        self.assertIsNone(seen["accepted_units"])
        self.assertEqual(len(seen["groups"]), 2)

    def test_conflicting_results_preserve_uncontested_acceptance(self):
        for rows in permutations([A, RETURN, replace(RETURN, result="E")]):
            seen = review(rows)
            self.assertEqual(seen["accepted_units"], 1)
            self.assertEqual(seen["groups"][0]["delivery"], "conflict")

    def test_terms_changed(self):
        seen = review([A, replace(RETURN, terms="differ")])
        self.assertIsNone(seen["accepted_units"])
        self.assertTrue(seen["groups"][0]["terms_conflict"])
        self.assertEqual(seen["groups"][0]["delivery"], "conflict")

    def test_different_workers_can_observe_same_proof(self):
        g, = review([RETURN, replace(RETURN, worker="X")])["groups"]
        self.assertEqual(g["delivery"], "verified")

    def test_no_cross_issuer_evidence(self):
        g, h = review([A, replace(RETURN, issuer="J")])["groups"]
        self.assertEqual(g["delivery"], "unknown")
        self.assertIs(h["accepted"], False)

    def test_case_sensitive(self):
        self.assertEqual(review([A, row("a")])["accepted_units"], 2)

    def test_structured_key(self):
        self.assertEqual(review([row("a", issuer="A", coordinator="B_C"),
                                 row("a", issuer="A_B", coordinator="C")])["accepted_units"], 2)

    def test_invalid_field_does_not_silently_merge(self):
        for field in ("issuer", "coordinator", "assignment", "worker", "terms"):
            for value in (0, True, "", "a b", "a\n", "a/b", "x" * 97, "Α"):
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    review([A, replace(A, **{field: value})])

    def test_unusable_timestamp(self):
        for v in (True, "3", -1, 3.0, 2**53):
            with self.assertRaises(ValueError):
                review([replace(A, seen=v)])

    def test_incomplete_verdict(self):
        for change in ({"kind": "pending"}, {"result": "R"},
                       {"kind": "delivered"}, {"kind": "miss", "result": "R"}):
            with self.assertRaises(ValueError):
                review([replace(A, **change)])

    def test_bounds(self):
        for bad in (None, {}, [None], [], [A] * 4097, iter([A])):
            with self.assertRaises(ValueError):
                review(bad)

    def test_duplicate_pairs_never_justify_action(self):
        for pair in PAIRS:
            result = review(pair * 2)
            self.assertEqual(result["accepted_units"], review(pair)["accepted_units"])
            for key in ("payment_inferred", "payment_authorized", "retry_authorized"):
                self.assertIs(result[key], False)

    def test_every_pair_against_sql(self):
        inputs = list(product("IJ", "CD", ["A", "B", None], "WX", "TU"))
        pairs = list(enumerate(product(inputs, repeat=2)))
        self.assertEqual(len(pairs), 2304)
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE e (pair, issuer, coordinator, slot, worker, terms)")
            db.executemany("INSERT INTO e VALUES (?,?,?,?,?,?)",
                           [(i, *v) for i, pair in pairs for v in pair])
            reference = dict(db.execute("""
                WITH units AS (
                    SELECT pair, issuer, coordinator, slot,
                           COUNT(DISTINCT terms) AS versions
                    FROM e GROUP BY pair, issuer, coordinator, slot
                )
                SELECT pair, CASE WHEN COUNT(slot)=COUNT(*) AND MAX(versions)=1
                                  THEN COUNT(*) ELSE NULL END
                  FROM units GROUP BY pair
            """))
        self.assertEqual(len(reference), len(pairs))
        for i, pair in pairs:
            facts = [row(s, 101 + n * 48, w, a, c, t)
                     for n, (a, c, s, w, t) in enumerate(pair)]
            self.assertEqual(review(facts)["accepted_units"], reference[i], pair)


if __name__ == "__main__":
    unittest.main()
