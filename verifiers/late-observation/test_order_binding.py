"""Toy histories for two reports given to the agent community."""
import itertools
import unittest
from copy import deepcopy

from closeout import version, compare
from demo import close, now, paid
from order_binding import booking, reconcile


def terms(order, closed=False):
    return dict(order=order, amount=1275, closed=closed)


def pair(event, order):
    return dict(event=event, order=order)


def observed(event=53):
    return dict(event=event, amount=1275, earliest=paid["earliest"],
                latest=paid["latest"], learned=paid["learned"])


def record():
    return dict(case=11, as_of=now, terms=[terms(1), terms(2), terms(3)],
                assignments=[pair(53, 1)])


def example():
    b = record()
    original = booking(close, b, [observed()], version(b))
    b["assignments"][0]["order"] = 3
    separate = booking(close, b, [observed()], version(b))
    return original, separate


def exports():
    return dict(case=12, as_of=now, terms=[terms(1, True), terms(3)],
                assignments=[pair(44, 1)])


class Checks(unittest.TestCase):
    def test_only_one_fact_changes(self):
        a, b = example()
        first, other = a["notice"], b["notice"]
        self.assertEqual(first, compare(close, [paid], now))
        self.assertEqual(other, compare(close, [], now))
        self.assertEqual(first["original"], other["original"])
        self.assertEqual(other["original_at_cutoff"], "receipt_unconfirmed")
        self.assertEqual(other["first_payment"], "unknown")
        self.assertEqual(other["successor"], "preserve_existing_booking")
        self.assertEqual(other["remedy"], "unresolved")
        self.assertIsNone(other["correction"])
        self.assertEqual(b["comparison"]["events"][0]["assigned_to"], 3)
        self.assertNotEqual(a["handoff"], b["handoff"])
        for r in (first, other):
            self.assertFalse(any(v for k, v in r.items() if k.startswith("authorizes_")))

    def test_reject_claim_for_other_order_in_single_case_api(self):
        with self.assertRaises(ValueError):
            compare(close, [dict(paid, order=3)], now)

    def test_claim_does_not_create_assignment(self):
        b = record()
        b["assignments"] = []
        result = reconcile(b, [observed()], [pair(53, 1)], version(b))
        self.assertTrue(result["events"][0]["transfer_seen"])
        self.assertEqual(result["additional"], 0)
        self.assertEqual(result["events"][0]["state"], "missing_assignment")
        self.assertEqual(booking(close, b, [observed()], version(b))["notice"], compare(close, [], now))

    def test_stale_receipt_cannot_change_orders(self):
        b = record()
        old = version(b)
        b["assignments"][0]["order"] = 3
        with self.assertRaises(ValueError):
            booking(close, b, [observed()], old)

    def test_collision_and_amount(self):
        for extra in [pair(53, 3), pair(54, 1), pair(54, 4), pair(54, True)]:
            b = record()
            b["assignments"].append(extra)
            with self.assertRaises(ValueError):
                booking(close, b, [observed()], version(b))
        b = record()
        bad = dict(observed(), amount=1274)
        for evidence in [[bad], [observed(), bad], [observed(), dict(observed(), learned=now)]]:
            with self.assertRaises(ValueError):
                booking(close, b, evidence, version(b))

    def test_both_closed_and_current_routes(self):
        b = exports()
        proofs = [observed(44), observed(45)]
        a = reconcile(b, proofs, [pair(44, 3)], version(b))
        self.assertEqual(a["events"][0]["state"], "closed_overlap")
        self.assertEqual(a["previous"], [1])
        self.assertEqual(a["additional"], 0)
        self.assertFalse(a["changes_closed_orders"])
        c = reconcile(b, proofs, [pair(45, 3)], version(b))
        self.assertEqual(c["events"][1]["state"], "missing_assignment")
        self.assertTrue(c["events"][1]["transfer_seen"])
        self.assertEqual(c["additional"], 0)
        b["assignments"].append(pair(45, 3))
        accepted = reconcile(b, proofs, [pair(45, 3)], version(b))
        self.assertEqual(accepted["additional"], 1275)
        conflict = reconcile(b, proofs, [pair(45, 3), pair(45, 1)], version(b))
        self.assertEqual(conflict["additional"], 0)
        self.assertEqual(conflict["events"][1]["state"], "claim_conflict")
        self.assertFalse(accepted["authorizes_payment"])

    def test_all_presentations_agree(self):
        b = exports()
        b["assignments"].append(pair(45, 3))
        old = deepcopy(b)
        results = set()
        for events in itertools.permutations([observed(44), observed(45), observed(45)]):
            for rows in itertools.permutations([pair(44, 1), pair(45, 3), pair(45, 3)]):
                v = reconcile(b, list(events), list(rows), version(b))
                results.add(version(v))
        self.assertEqual(len(results), 1)
        self.assertEqual(v["additional"], 1275)
        self.assertEqual(old, b)

    def test_one_order_with_two_claims(self):
        b = exports()
        b["assignments"].append(pair(45, 3))
        problems = reconcile(b, [observed(44), observed(45)],
                             [pair(44, 3), pair(45, 3)], version(b))
        self.assertEqual(problems["additional"], 0)
        self.assertEqual([r["state"] for r in problems["events"]],
                         ["closed_overlap", "claim_conflict"])

    def test_unrelated_observation_updates_evidence_only(self):
        b = record()
        b["assignments"][0]["order"] = 3
        original = booking(close, b, [observed()], version(b))
        later = booking(close, b, [dict(observed(), learned=now)], version(b))
        self.assertEqual(original["notice"], later["notice"])
        self.assertNotEqual(original["handoff"], later["handoff"])

    def test_no_receipt(self):
        b = record()
        a = reconcile(b, [], [pair(53, 1)], version(b))
        self.assertEqual(a["events"][0]["state"], "no_receipt")
        self.assertEqual(a["additional"], 0)
        self.assertEqual(booking(close, b, [], version(b))["notice"], compare(close, [], now))
        b = exports()
        with self.assertRaises(ValueError):
            reconcile(b, [], [], version(b))


if __name__ == "__main__":
    unittest.main()
