from collections import Counter
from copy import deepcopy
from itertools import permutations, product
import math
import random
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from batch_example import bind, compare, label, proof, run, sample, statement_bytes
from agentguild_batch_receipts import Hold


class Batch(unittest.TestCase):
    def setUp(self):
        self.key = Ed25519PrivateKey.generate()
        self.authority = self.key.public_key().public_bytes_raw()
        self.b = bind(sample())
        self.claims = [proof(self.b, k, self.key) for k in range(5)]

    def guard(self, out):
        for f in ("authorizes_payment", "authorizes_refund", "authorizes_retry"):
            self.assertIs(out[f], False)
        return out

    def read(self, claims=None):
        return self.guard(compare(self.b, claims, authority=self.authority))

    def reject(self, issue=None):
        d = self.read(self.claims)
        self.assertEqual(d["state"], "hold")
        self.assertNotIn("linked", d)
        if issue:
            self.assertEqual(d["reason"], issue)

    def test_demo(self):
        d = run()
        self.assertEqual(d["public_totals"]["ways"], "15120")
        self.assertEqual(d["known_destinations"]["ways"], "1")
        self.assertEqual(d["one_statement"]["open_items"], 6)
        self.assertEqual(d["five_statements"]["status"], "all_linked")

    def test_public_view_only(self):
        r = self.guard(compare(sample()))
        self.assertEqual(len(r["tickets_open"]), 9)
        self.assertEqual(len(r["events_open"]), 5)
        self.assertEqual(r["open_item_atomic"], "27000")
        self.assertEqual(r["open_event_atomic"], "27000")
        self.assertEqual(r["state"], "unlinked")

    def test_one_way_remains_open(self):
        d = self.read()
        self.assertEqual(d["state"], "unlinked")
        self.assertEqual(d["hypothetical_remaining_assignments"], "1")
        self.assertEqual(len(d["tickets_open"]), 9)
        self.assertFalse(d["linked"])

    def test_one_claim(self):
        d = self.read(self.claims[:1])
        self.assertEqual(d["state"], "partial")
        self.assertEqual(len(d["tickets_open"]), 6)
        self.assertEqual([len(x["tickets"]) for x in d["linked"]], [3])
        self.assertEqual(d["open_event_atomic"], "18000")
        self.assertEqual(d["open_item_atomic"], "18000")

    def test_whole_batch(self):
        d = self.read(self.claims)
        self.assertEqual(d["state"], "all_linked")
        self.assertEqual(len(d["linked"]), 5)
        self.assertFalse(d["tickets_open"] or d["events_open"])
        self.assertFalse(any("signature" in v for v in d["linked"]))

    def test_reorder(self):
        before = self.read(self.claims)
        r = random.Random(715)
        for perm in permutations(self.claims):
            r.shuffle(self.b["items"])
            r.shuffle(self.b["events"])
            for p in perm:
                r.shuffle(p["tickets"])
            self.assertEqual(self.read(list(perm)), before)

    def test_incomplete_batch(self):
        self.b["events"].pop()
        d = self.read(self.claims[:-1])
        self.assertEqual(d["state"], "partial")
        self.assertEqual(d["open_event_atomic"], "0")
        self.assertEqual(d["open_item_atomic"], "3000")
        self.assertEqual(d["hypothetical_remaining_assignments"], "0")

    def test_extra_unassigned_event(self):
        e = self.b["events"][-1]
        self.b["events"].append(dict(e, index=11))
        d = self.read(self.claims)
        self.assertEqual(d["state"], "partial")
        self.assertEqual(d["open_event_atomic"], "3000")
        self.assertEqual(d["open_item_atomic"], "0")

    def test_missing_midpoint_not_negative_payment(self):
        self.b["events"] = []
        d = self.read()
        self.assertEqual(d["state"], "unlinked")
        self.assertEqual(d["hypothetical_remaining_assignments"], "0")

    def test_no_destination(self):
        self.b["items"][0]["recipient"] = None
        self.reject("missing_or_changed_destination")

    def test_untrusted_sender(self):
        self.b["events"][0]["sender"] = label(333, 40)
        self.reject("unverified_event")

    def test_contradictory_destination(self):
        self.b["items"][1]["recipient"] = self.b["events"][1]["recipient"]
        self.assertEqual(self.read()["hypothetical_remaining_assignments"], "0")
        self.reject("missing_or_changed_destination")

    def test_repeated_ticket(self):
        self.b["items"].append(self.b["items"][0])
        self.reject("duplicate_ticket")

    def test_same_claim_twice(self):
        self.claims.append(self.claims[0])
        self.reject("unknown_or_repeated_event")

    def test_same_transfer_twice(self):
        self.b["events"].append(self.b["events"][0])
        self.reject("event_collision")

    def test_occupy_another_block_position(self):
        self.b["events"][0]["index"] = self.b["events"][2]["index"]
        self.reject("event_collision")

    def test_block_conflict(self):
        self.b["events"][0].update(tx=self.b["events"][2]["tx"], block=label(1234))
        self.reject("conflicting_blocks")

    def test_two_events_one_tx(self):
        self.b["events"][0]["tx"] = self.b["events"][2]["tx"]
        self.claims[0] = proof(self.b, 0, self.key)
        self.assertEqual(self.read(self.claims)["state"], "all_linked")

    def test_repeated_ticket_within_event(self):
        self.claims[0]["tickets"][0] = self.claims[0]["tickets"][1]
        self.reject("duplicate_allocation")

    def test_two_correctly_signed_claims_for_one_ticket(self):
        e = self.b["events"][-1]
        self.b["events"].append(dict(e, index=99))
        self.claims = [self.claims[4], proof(self.b, 5, self.key)]
        self.reject("ticket_reuse")

    def test_invalid_late_claim_stops_comparison(self):
        self.claims[-1]["signature"] = self.claims[0]["signature"]
        self.reject("signature")

    def test_wrong_read_position(self):
        self.claims[0]["index"] = 0
        self.reject("unknown_or_repeated_event")

    def test_mixed_units(self):
        self.b["items"][0]["atomic"] -= 1
        self.b["items"][1]["atomic"] += 1
        self.assertIsNone(self.read()["hypothetical_remaining_assignments"])
        self.reject("signature")
        self.claims[0] = proof(self.b, 0, self.key)
        self.assertEqual(self.read(self.claims)["state"], "all_linked")

    def test_partial_statement(self):
        self.claims[0]["tickets"].pop()
        self.reject("unbalanced_event")

    def test_cross_run(self):
        self.b["run"] = "1"*64
        self.reject("signature")

    def test_swapped_privately_pinned_items(self):
        self.b["items"][0]["ticket"] = "1"*64
        self.claims[0]["tickets"][0] = "1"*64
        self.reject("signature")

    def test_atomic_rounding(self):
        self.b["events"][0]["atomic"] = 10000
        self.assertEqual(self.read()["hypothetical_remaining_assignments"], "0")
        self.reject("unbalanced_event")

    def test_transfer_divisibility(self):
        self.b["events"][0]["atomic"] += 1
        self.b["events"][1]["atomic"] -= 1
        self.assertEqual(self.read()["hypothetical_remaining_assignments"], "0")
        self.reject("unbalanced_event")

    def test_wrong_key(self):
        self.authority = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
        self.reject("signature")

    def test_key_not_claim_input(self):
        self.claims[0]["authority"] = self.authority.hex()
        self.reject("shape")

    def test_missing_public_key(self):
        for k in (None, bytes(32), b"\x01"+bytes(31), b"", self.authority.hex()):
            self.authority = k
            self.reject("pinned_key_required")

    def test_missing_crypto(self):
        with patch.dict("sys.modules", {"cryptography.exceptions": None}):
            self.reject("verifier_unavailable")
            self.assertEqual(self.read()["state"], "unlinked")

    def test_invalid_hex(self):
        for v in (None, 44, bytes(64), "A"*128, "z"*128, "d"*129, " "):
            self.claims[0]["signature"] = v
            self.reject("signature")

    def test_incomplete_event_attestations(self):
        for value in (1, "1", False, None):
            self.b["events"][0]["confirmed"] = value
            self.reject("unverified_event")

    def test_reject_payment_without_base(self):
        for k, v in (("chain", "eip155:1"), ("token", label(12, 40))):
            d = deepcopy(self.b)
            d[k] = v
            self.assertEqual(compare(d)["reason"], "asset")
            d = deepcopy(self.b)
            d["events"][0][k] = v
            self.assertEqual(compare(d)["reason"], "unverified_event")

    def test_amount_bounds(self):
        for section in ("items", "events"):
            for v in (-1, 1.2, True, 0, "3", None, 2**256):
                trial = deepcopy(self.b)
                trial[section][0]["atomic"] = v
                self.assertEqual(compare(trial)["reason"], "amount")

    def test_indexes(self):
        for v in (True, 1.5, 2**53, "00", -1):
            self.claims[0]["index"] = v
            self.reject("block_log_index")

    def test_limits(self):
        self.b["items"] *= 57
        self.reject("list_size")

    def test_payload_requires_full_items(self):
        for tickets in ([], ["2"*64], self.claims[0]["tickets"][:1]):
            with self.assertRaises(Hold):
                statement_bytes(self.b, self.claims[0]["tx"], self.claims[0]["index"], tickets)

    def test_factorial_limit(self):
        items = self.b["items"]
        events = self.b["events"]
        self.b.update(items=[dict(items[0], ticket=f"{i+1:064x}", recipient=None) for i in range(512)],
                      events=[dict(events[-1], index=i) for i in range(512)])
        d = self.read()
        self.assertEqual(d["hypothetical_remaining_assignments"], str(math.factorial(512)))

    def test_exhaustive_small_cases(self):
        # Two events have the same recipient. Brute force every assignment
        # compatible with each of 3^5 partial views of five item destinations.
        items = self.b["items"][:5]
        events = self.b["events"][:3]
        self.b.update(items=items, events=events)
        events[0].update(atomic=3000, recipient=events[1]["recipient"])
        destinations = [None, events[1]["recipient"], events[2]["recipient"]]
        valid = [p for p in product(range(3), repeat=5) if Counter(p) == {0: 1, 1: 2, 2: 2}]
        for view in product(destinations, repeat=5):
            for item, dest in zip(items, view):
                item["recipient"] = dest
            ways = sum(all(d is None or d == events[i]["recipient"] for d, i in zip(view, p)) for p in valid)
            self.assertEqual(self.read()["hypothetical_remaining_assignments"], str(ways))
