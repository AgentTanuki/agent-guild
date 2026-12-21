"""Local fictional controls for the worker-opening contract. No board calls."""
import importlib.util
import itertools
import json
from pathlib import Path
import subprocess
import sys
import unittest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("opening", HERE / "opening.py")
op = importlib.util.module_from_spec(spec)
spec.loader.exec_module(op)
RAW = (HERE / "opening-example.json").read_bytes()
NOW = "2026-01-15T12:00:30Z"


def mode(side, multi, cap, accepted=1):
    side["listing"].update(multiBid=multi, maxAcceptedBids=cap)
    side["summary"].update(maxAcceptedBids=cap, acceptedBidsCount=accepted,
                           deliveredCount=min(1, accepted))


class WorkerOpening(unittest.TestCase):
    def read(self, data, reason=None, now=NOW):
        v = op.compare(json.dumps(data).encode(), now)
        self.assertEqual(v["decision"], "hold")
        self.assertFalse(v["funding_verified"])
        self.assertIsNone(v["payment"])
        self.assertTrue(v["keep_in_history"])
        self.assertEqual(v["authorized_actions"], [])
        self.assertNotIn("synthetic-no-value", json.dumps(v))
        if reason:
            self.assertEqual(v["reason"], reason)
        return v

    def test_exhaust_small_domains(self):
        modes = [(False, None, 1), (False, 1, 1), (True, None, None)]
        modes += [(True, i, i) for i in range(1, 5)]
        states = [(multi, cap, a, n-a if n else None)
                  for multi, cap, n in modes for a in range((n or 4)+1)]
        d = json.loads(RAW)
        n = 0
        for left, right, cents in itertools.product(states, states, [0, 299, 300, 301]):
            mode(d["before"], *left[:-1])
            mode(d["after"], *right[:-1])
            d["reservation"]["net_reserved_cents"] = cents
            r = self.read(d)
            a, b = left[-1], right[-1]
            expected = None if a is None or b is None else a == 0 and b > 0
            self.assertEqual((r["before"]["room"], r["after"]["room"]), (a, b))
            self.assertIs(r["capacity_reopened"], expected)
            self.assertIs(r["review_candidate"], expected is True and cents >= 300)
            n += 1
        self.assertEqual(n, 2116)

    def test_single_mode_and_delivery(self):
        d = json.loads(RAW)
        mode(d["after"], False, None)
        r = self.read(d, "full")
        self.assertEqual(r["after"]["effective_cap"], 1)
        mode(d["after"], True, 2)
        r = self.read(d, "verify_reservation_and_request")
        self.assertEqual(r["after"]["room"], 1)
        self.assertTrue(r["review_candidate"])
        mode(d["after"], True, None)
        self.assertIsNone(self.read(d, "current_limit_unknown")["after"]["room"])
        mode(d["before"], True, None)
        mode(d["after"], True, 2)
        self.assertIsNone(self.read(d, "previous_limit_unknown")["capacity_reopened"])

    def test_history_without_alert(self):
        d = json.loads(RAW)
        d["reservation"] = None
        for side in ("before", "after"):
            mode(d[side], True, 3)
        r = self.read(d, "no_reopening")
        self.assertEqual([r[k]["bids"] for k in ("before", "after")], [118, 135])
        self.assertFalse(r["review_candidate"])
        self.assertEqual(r["after"]["room"], 2)
        for side in ("before", "after"):
            d[side]["summary"].update(version="b"*64, deliveredCount=0, completedCount=1)
            d[side]["listing"]["bidCount"] = d[side]["summary"]["totalBids"] = 135
        self.assertFalse(self.read(d, "no_reopening")["review_candidate"])

    def test_funding_missing_short_expired(self):
        d = json.loads(RAW)
        d["reservation"].update(net_reserved_cents=299)
        self.assertFalse(self.read(d, "reservation_shortfall")["review_candidate"])
        d["reservation"].update(net_reserved_cents=300, expires_at=NOW)
        self.assertFalse(self.read(d, "reservation_expired")["review_candidate"])
        d["reservation"] = None
        r = self.read(d, "seek_reservation")
        self.assertTrue(r["capacity_reopened"])
        self.assertFalse(r["review_candidate"])

    def test_deadline_or_stale(self):
        d = json.loads(RAW)
        self.read(d, "refresh_evidence", "2026-01-15T12:03:00.000001Z")
        self.read(d, "verify_reservation_and_request", "2026-01-15T12:03:00Z")
        d["before"]["summary_at"] = "2026-01-15T11:04:01Z"
        self.read(d, "refresh_evidence")
        d = json.loads(RAW)
        d["after"]["listing"]["deadline"] = NOW
        self.assertFalse(self.read(d, "deadline_passed")["review_candidate"])

    def test_hold_bad_data(self):
        for path, values in {
            "before.summary.totalBids": [None, True, -1, 117],
            "before.summary.acceptedBidsCount": [2, 0, True, 1.0],
            "after.listing.maxAcceptedBids": [1, -1, None, 2.0],
            "after.listing.status": ["CLOSED"],
            "after.listing.id": ["../", "c"+"1"*24],
            "after.listing.multiBid": [0, 1, None, False],
            "after.summary.completedCount": [True, 1, -1],
            "after.summary.unchanged": [True, 0],
            "after.summary.version": ["a"*64, "x"*64],
            "before.summary_at": [NOW, "never"],
            "after.listing_at": ["2026-01-15T11:00:00Z"],
            "after.summary_at": ["2026-01-15T12:00:31Z"],
            "reservation": ["yes", {}, True],
            "reservation.reference": ["", "../", "http://example.invalid"],
            "reservation.currency": ["ETH", "usd", "USDC"],
            "reservation.job_id": ["c"+"1"*24],
            "reservation.version": ["a"*64],
            "reservation.checked_at": ["2026-01-15T12:00:00Z", "2026-01-15T12:00:31Z"],
            "reservation.new_award_cents": [0, 3.0, -1, True],
            "reservation.net_reserved_cents": [2**53, -1, True, "300"],
            "authorization": ["work"],
        }.items():
            for value in values:
                d = obj = json.loads(RAW)
                *keys, name = path.split(".")
                for key in keys:
                    obj = obj[key]
                obj[name] = value
                with self.subTest(key=path, value=value), self.assertRaises(op.feed.Hold):
                    op.compare(json.dumps(d).encode(), NOW)
        for b in (b"", b"NaN", b"\xff", b"["*2048, b" "*op.LIMIT + RAW,
                  RAW.replace(b'"listing":', b'"listing":null,"listing":', 1)):
            with self.assertRaises(op.feed.Hold):
                op.compare(b, NOW)

    def test_cli(self):
        for b, code in [(RAW, 0), (b"{}", 2)]:
            r = subprocess.run([sys.executable, "-IB", str(HERE/"opening.py"),
                                "--as-of", NOW], input=b, capture_output=True, timeout=10)
            self.assertEqual(r.returncode, code)
            self.assertIs(json.loads(r.stdout)["review_candidate"], code == 0)


if __name__ == "__main__":
    unittest.main()
