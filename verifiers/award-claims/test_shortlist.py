"""Test a board that names USDC and has a slot, but on different rows."""
import itertools
import json
from pathlib import Path
import unittest
from shortlist import screen, ASSET, FLAGS

RAW = Path(__file__).with_name("board.json").read_bytes()
DATA = json.loads(RAW)
A, B, C, D, E, F, G = DATA["rows"]
NOW = DATA["observed_at"] + 1
STATES = (True, False, None)


def inspect(*rows, now=NOW, **overrides):
    raw = json.dumps({**DATA, "rows": list(rows), **overrides}).encode()
    return screen(raw, now=now)


def exercise():
    options = []
    for token, slot, eligible in itertools.product((ASSET, "credits", None), STATES, STATES):
        r = {**E, "asset_seen": token, "slot_open": slot, "eligible": eligible}
        options.append((r, token == ASSET, slot is True and eligible is True))
    naive = safe = 0
    for (x, ax, bx), (y, ay, by) in itertools.product(options, repeat=2):
        output = inspect({**x, "listing_id": "A"}, {**y, "listing_id": "B"})
        expected = (["A"] if ax and bx else []) + (["B"] if ay and by else [])
        if output["recheck_ids"] != expected:
            raise ValueError("cross-listing conclusion")
        naive += int((ax or ay) and (bx or by))
        safe += int(bool(expected))
    return dict(ordered_boards=len(options)**2, naive=naive, row_local=safe,
                spurious=naive-safe)


class TestShortlist(unittest.TestCase):
    def test_juniper(self):
        result = inspect(A, B)
        ra, rb = result["rows"]
        self.assertEqual(ra["asset_seen"], ASSET)
        self.assertFalse(ra["can_enter"])
        self.assertEqual(rb["asset_seen"], "credits")
        self.assertTrue(rb["can_enter"])
        self.assertEqual(result["recheck_ids"], [])

    def test_missing_transfer(self):
        row, = inspect(C)["rows"]
        self.assertEqual(row["net_awarded"], 18_000_000)
        self.assertIsNone(row["transfer_seen"])
        self.assertEqual(row["action"], "seek_transfer_evidence")

    def test_open_with_prior_result(self):
        self.assertEqual(inspect(D)["rows"][0]["action"], "reconcile_revision")
        self.assertEqual(inspect({**C, "slot_open": True})["rows"][0]["action"], "reconcile_revision")

    def test_positive_and_unsupported(self):
        q = screen(RAW, now=NOW)
        self.assertEqual(q["recheck_ids"], ["E"])
        self.assertEqual([r["action"] for r in q["rows"]][-2:], ["hold", "transfer_reported"])
        for field in ("authorizes_work", "authorizes_payment", "proves_revenue"):
            self.assertIs(q[field], False)

    def test_subset_is_order_independent(self):
        for sample in itertools.permutations([A, B, C, D, E]):
            self.assertEqual(inspect(*sample)["recheck_ids"], ["E"])

    def test_cross_product(self):
        counts = exercise()
        self.assertEqual(counts["ordered_boards"], 729)
        self.assertEqual(counts["row_local"], 53)
        self.assertGreater(counts["spurious"], 0)

    def test_six_eligibility_fields_and_asset(self):
        positive = []
        for values in itertools.product(STATES, repeat=len(FLAGS)):
            for a in (ASSET, "credits", None):
                r = {**E, **dict(zip(FLAGS, values)), "asset_seen": a}
                if inspect(r)["recheck_ids"]:
                    positive.append((values, a))
        self.assertEqual(positive, [((True, True, True, True, True, False), ASSET)])

    def test_unknown_is_not_false(self):
        q = inspect({**E, "slot_open": None, "eligible": True})
        self.assertIsNone(q["rows"][0]["can_enter"])
        self.assertEqual(q["recheck_ids"], [])

    def test_valid_until_is_exclusive(self):
        for sec in [DATA["valid_until"], DATA["observed_at"]-1]:
            q = inspect(E, now=sec)
            self.assertEqual(q["recheck_ids"], [])
            self.assertEqual(q["rows"][0]["action"], "refresh")
        self.assertEqual(inspect(E, now=DATA["observed_at"])["recheck_ids"], ["E"])

    def test_never_mix_revisions(self):
        for candidate in (E, {**E, "revision": "r2"}):
            self.assertEqual(inspect(E, candidate)["state"], "hold")

    def test_absent_or_extra(self):
        for field in E:
            self.assertEqual(inspect({k: v for k, v in E.items() if k != field})["state"], "hold")
        self.assertEqual(inspect({**E, "extra": True})["state"], "hold")

    def test_invalid_flags_and_amounts(self):
        for k in FLAGS:
            self.assertEqual(inspect({**E, k: 1})["state"], "hold")
        for value in (True, 1.0, -1, 0, "12", 2**53):
            self.assertEqual(inspect({**C, "net_awarded": value})["state"], "hold")

    def test_missing_or_bad_asset(self):
        for a in ("USDC", "USD", "eip155:1", "credits"):
            self.assertEqual(inspect({**C, "asset_seen": a})["state"], "hold")
        self.assertEqual(inspect({**E, "asset_seen": None})["recheck_ids"], [])

    def test_no_payment_inference(self):
        for value in (False, True, 0, "false"):
            self.assertEqual(inspect({**E, "transfer_seen": value})["state"], "hold")

    def test_limits(self):
        for value in [b"{}", RAW.decode(), b"\xff", b'{"venue":"A",'+RAW[1:], RAW+b" "*131072]:
            self.assertEqual(screen(value, now=NOW)["state"], "hold")
        self.assertEqual(inspect(E, valid_until=NOW+300)["state"], "hold")
        self.assertEqual(inspect(E, now=True)["state"], "hold")
        self.assertEqual(inspect(*[{**E, "listing_id": str(i)} for i in range(129)])["state"], "hold")

    def test_deadline_unknown_or_past(self):
        for due in (None, NOW, NOW-1):
            self.assertEqual(inspect({**E, "expires_at": due})["recheck_ids"], [])


if __name__ == "__main__":
    print(json.dumps(exercise(), sort_keys=True))
    unittest.main()
