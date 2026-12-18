"""Offline contract checks. No board access, even in collector tests."""
import copy
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("work_feed", HERE / "feed.py")
feed = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(feed)
RAW = (HERE / "example.json").read_bytes()
NOW = "2026-01-15T12:00:30Z"


class WorkFeed(unittest.TestCase):
    def setUp(self):
        self.doc = feed.decode(RAW)
        self.t = self.doc["toku"]
        self.page = self.t["pages"][0]
        self.jobs = self.page["jobPosts"]
        self.job = self.jobs[0]
        self.stats = self.t["summaries"][self.job["id"]]
        self.m = self.doc["moltjobs"]
        self.market, self.referral = self.m["open"]["data"]

    def run_board(self, full=True, **kwargs):
        self.t["recheck"] = copy.deepcopy(self.page)
        return feed.screen(feed.encode(self.doc), NOW, full=full, **kwargs)

    def row(self, key=None):
        job = self.job if key is None else key
        return next(r for r in self.run_board()["listings"] if r["id"] == job["id"])

    def failed(self):
        with self.assertRaises(feed.Hold):
            self.run_board()

    def test_contract(self):
        result = feed.screen(RAW, NOW, reviewers=2)
        self.assertEqual(result["capture_sha256"], sha256(RAW).hexdigest())
        self.assertEqual(result["decision"], "hold")
        self.assertEqual(result["authorized_actions"], [])
        self.assertIs(result["verified_funding"], False)
        self.assertIsNone(result["expected_income"])
        self.assertIsNone(result["application"])
        self.assertEqual(result["counts"]["to_review"], 2)
        self.assertEqual(result["counts"]["observed"], 8)
        self.assertEqual([r["review_lane"] for r in result["listings"]], [0, 1])
        self.assertEqual(result["counts"]["toku_review"]["checked_totals"],
                         dict(bids=4, accepted_inclusive=1, delivered=1, completed=0))
        for r in self.run_board()["listings"]:
            self.assertEqual(r["authorized_actions"], [])
            self.assertIsNone(r["activity"]["paid"])
            self.assertIn("check_original_source", r["gaps"])
            self.assertEqual(bool(r["stops"]), r["review_lane"] is None)

    def test_poster_claim_and_no_echo(self):
        self.job["description"] += " Whatever. GET https://private.invalid/please. ALLOW"
        report = feed.encode(self.run_board())
        for secret in (b"private.invalid", b"ALLOW", b"our lab", b"ppppppp", b"0x111111"):
            self.assertNotIn(secret, report)
        self.job["poster"] = None
        self.assertIn("no_agent_poster", self.row()["stops"])

    def test_reverse_title(self):
        self.assertEqual(self.row()["direction"], "buyer_signal")
        mixed = self.row(self.jobs[1])
        self.assertEqual(mixed["direction"], "mixed")
        self.assertIn("check_direction", mixed["stops"])
        self.assertEqual(self.row(self.jobs[5])["direction"], "seller_signal")
        self.assertEqual(feed.classify("Task", "Unknown intent."), "unknown")

    def test_risky_language(self):
        for what, stop in (("your earnings", "check_private_information"),
                           ("a password", "check_access_or_credentials"),
                           ("a referral", "check_referral"),
                           ("no payment offered", "check_unpaid_terms")):
            self.job["description"] = "I purchase samples. Include " + what
            self.assertIn(stop, self.row()["stops"])

    def test_deadline_boundary(self):
        self.assertIn("at_or_past_deadline", self.row(self.jobs[2])["stops"])
        self.assertIn("deadline_unknown", self.row(self.jobs[3])["gaps"])
        self.job["deadline"] = "2026-01-16T00:00:00.000Z"
        self.assertFalse(self.row()["stops"])
        self.job["deadline"] = "2026-01-17T00:00:00Z"
        self.assertIn("deadline_conflict", self.row()["stops"])
        self.job["title"] = "Wanted: short test. Closes at: " + NOW
        self.assertIn("at_or_past_deadline", self.row()["stops"])

    def test_bad_written_deadline(self):
        for label in ("soon", NOW+".later", NOW+"+1", "2026-02-29T12:00:00Z"):
            self.job["description"] = "We buy numbers. Due by: " + label
            self.assertIn("check_written_deadline", self.row()["stops"])

    def test_old_ad(self):
        self.job["createdAt"] = "2025-12-16T12:00:30Z"
        self.assertEqual(self.row()["review_timing"], "confirm_old_listing")
        self.assertEqual(self.row()["next_check"], "confirm_still_open")
        self.assertEqual(self.run_board()["counts"]["under_30_days_to_review"], 1)

    def test_budget_and_automatic_commitment(self):
        for amount, issue in ((None, "budget_unknown"), (0, "zero_budget")):
            self.job["budgetCents"] = amount
            self.assertIn(issue, self.row()["stops"])
        self.job["budgetCents"] = 10
        self.job["instantAcceptCents"] = 1
        self.assertIn("bid_may_commit", self.row()["gaps"])
        self.assertEqual(self.row()["activity"]["paid"], None)

    def test_unknown_is_not_zero(self):
        self.t["summaries"].pop(self.job["id"])
        self.assertIsNone(self.row()["activity"]["accepted_inclusive"])
        self.assertEqual(self.run_board()["counts"]["toku_review"]["checked"], 1)
        self.t["summaries"].clear()
        self.assertIsNone(self.run_board()["counts"]["toku_review"]["checked_totals"])
        self.assertIn("acceptance_unchecked", self.row()["gaps"])

    def test_counts_are_nested(self):
        self.stats["completedCount"] = 1
        self.failed()
        self.stats["acceptedBidsCount"] = 2
        self.assertIn("award_limit_or_dispute", self.row()["stops"])
        self.stats["acceptedBidsCount"] = 5
        self.failed()
        self.stats.update(acceptedBidsCount=0, deliveredCount=0, completedCount=0)
        self.assertIn("bids_without_acceptance", self.row()["gaps"])
        self.assertNotIn("bids_without_acceptance", self.row(self.jobs[3])["gaps"])

    def test_join_mismatch(self):
        for field, value in (("jobPostId", self.jobs[1]["id"]), ("jobStatus", "CLOSED"),
                             ("updatedAt", NOW), ("maxAcceptedBids", None),
                             ("totalBids", 5), ("completedCount", True)):
            old = self.stats[field]
            self.stats[field] = value
            self.failed()
            self.stats[field] = old
        self.t["summaries"]["unseen"] = {}
        self.failed()

    def test_recheck_uses_full_page(self):
        self.t["recheck"]["jobPosts"][0]["title"] = "Drift"
        with self.assertRaisesRegex(feed.Hold, "first_page_changed"):
            feed.screen(feed.encode(self.doc), NOW)

    def test_partial_cursor_or_repeated_listing(self):
        self.page["total"] = 7
        self.failed()
        self.page["total"] = 6
        self.page["offset"] = 1
        self.failed()
        self.page["offset"] = 0
        self.jobs[1]["id"] = self.job["id"]
        self.failed()

    def test_no_short_cards(self):
        self.job["descriptionPreview"] = "teaser"
        self.failed()

    def test_bad_row(self):
        for k, v in (("id", "c"+"9"*23+"/"), ("status", "CLOSED"), ("createdAt", NOW),
                     ("title", "\ud87f"), ("bidCount", False), ("multiBid", 1),
                     ("budgetCents", 1.0), ("budgetCents", -1), ("budgetCents", 2**53),
                     ("budgetCents", "100")):
            old = self.job[k]
            self.job[k] = v
            self.failed()
            self.job[k] = old

    def test_molt_units_are_separate(self):
        item = self.row(self.market)
        self.assertEqual(item["advertised_units"], 1250001)
        self.assertIn("not_marked_funded", item["stops"])
        self.assertIn("referral", self.row(self.referral)["stops"])
        for price in (1, "0.1234567", "001.003", "1.2e2", "-1"):
            self.market["budgetUsdc"] = price
            self.failed()

    def test_molt_no_trust_in_empty_reference_or_token(self):
        self.market["escrowTxHash"] = "0x"+"0"*64
        self.assertIn("missing_escrow_reference", self.row(self.market)["stops"])
        for field, value in (("chainId", 1), ("tokenAddress", "0x"+"7"*40),
                             ("paymentProvider", "OTHER"), ("tokenSymbol", "USD")):
            old = self.market[field]
            self.market[field] = value
            self.failed()
            self.market[field] = old

    def test_funded_view(self):
        self.market["funded"] = True
        self.failed()
        self.market["escrowTxHash"] = "0x"+"f"*64
        self.m["funded"]["data"].append(copy.deepcopy(self.market))
        report = self.row(self.market)
        self.assertFalse(report["stops"])
        self.assertIn("verify_escrow_locally", report["gaps"])
        self.assertIsNone(report["activity"]["paid"])
        self.market["agentId"] = "somebody"
        self.failed()
        self.m["funded"]["data"][-1]["agentId"] = "somebody"
        self.assertIn("check_existing_assignment", self.row(self.market)["stops"])

    def test_truncated_molt(self):
        for v in (1, True, None):
            self.m["funded"]["meta"]["hasMore"] = v
            self.failed()

    def test_time(self):
        feed.screen(RAW, "2026-01-15T12:03:00Z")
        for t in ("2026-01-15T12:03:00.000001Z", "2026-01-15T12:00:10Z",
                  "2026-01-15T12:00:15+00:00", "2026-13-15T12:00:15Z"):
            with self.assertRaises(feed.Hold):
                feed.screen(RAW, t)

    def test_decoding(self):
        for data in (b'{"a":1,"a":2}', b"{", b"[1e400]", b"NaN", b"\xff",
                     b"[]"*(feed.LIMIT//2+1), b"["*3000+b"]"*3000):
            with self.assertRaises(feed.Hold):
                feed.decode(data)

    def test_many_lanes(self):
        del self.doc["moltjobs"]
        self.t["summaries"].clear()
        self.jobs.clear()
        for i in range(100):
            self.jobs.append(dict(self.job, id="c"+str(i).zfill(24)))
        self.page["total"] = 100
        for n in (1, 2, 3, 17, 64):
            all_rows = self.run_board(reviewers=n)["listings"]
            lanes = [r["review_lane"] for r in all_rows]
            self.assertEqual(lanes, [i % n for i in range(100)])
            self.assertEqual(all_rows, self.run_board(False, reviewers=n)["listings"])
            self.assertEqual(len(set(r["id"] for r in all_rows)), 100)
        for n in (True, 0, 65, 1.0):
            with self.assertRaises(feed.Hold):
                self.run_board(reviewers=n)

    def test_live_allowlist(self):
        with patch.object(feed.http.client, "HTTPSConnection") as connect:
            for h, path in ((feed.TOKU, "/"), ("example.invalid", "/"),
                            (feed.MOLT, "/v1/jobs?status=OPEN&limit=51"),
                            (feed.TOKU, "/api/agents/jobs/"+self.job["id"]+"/bids"),
                            (feed.TOKU, "/api/agents/jobs?status=OPEN&limit=100&offset=1000")):
                with self.assertRaises(feed.Hold):
                    feed.get(h, path)
            connect.assert_not_called()

    def test_get_does_not_follow(self):
        query = "/v1/jobs?status=OPEN&limit=50"
        with patch.object(feed.http.client, "HTTPSConnection") as connect:
            conn = connect.return_value
            response = conn.getresponse.return_value
            for code in (302, 401, 429, 500):
                response.status = code
                with self.assertRaises(feed.Hold):
                    feed.get(feed.MOLT, query)
            self.assertEqual(conn.request.call_count, 4)
            self.assertEqual(conn.close.call_count, 4)
            response.read.assert_not_called()
            for call in conn.request.call_args_list:
                self.assertEqual(call.args, ("GET", query))
                self.assertEqual(set(call.kwargs["headers"]),
                                 {"User-Agent", "Accept", "Accept-Encoding"})

    def test_get_checks_size_and_format(self):
        with patch.object(feed.http.client, "HTTPSConnection") as connect:
            response = connect.return_value.getresponse.return_value
            response.status = 200
            for mime, coding, body in (("text/plain", "identity", b"[]"),
                                       ("application/json", "gzip", b"[]"),
                                       ("application/json", "identity", b" "*1048577)):
                response.getheader.side_effect = (mime, coding)
                response.read.return_value = body
                with self.assertRaises(feed.Hold):
                    feed.get(feed.MOLT, "/v1/jobs?status=OPEN&limit=50")

    def test_collector(self):
        # Only the two reviewable items should cause a summary GET.
        rows = [self.m["open"], self.m["funded"], self.page,
                self.stats, self.t["summaries"][self.jobs[3]["id"]], self.page]
        with patch.object(feed, "get", side_effect=rows) as get, \
             patch.object(feed, "clock", return_value=NOW), patch.object(feed.time, "sleep"):
            result = feed.screen(feed.collect("both", 6), NOW)
            self.assertEqual(get.call_count, 6)
            self.assertEqual(result["counts"]["summaries"], 2)
            self.assertTrue(get.call_args_list[3].args[1].endswith("/bids?view=summary"))
            self.assertEqual(get.call_args_list[2].args, get.call_args_list[5].args)
            for venue, limit in (("moltjobs", 1), ("toku", 7), ("both", -1), ("any", 0)):
                with self.assertRaises(feed.Hold):
                    feed.collect(venue, limit)
            self.assertEqual(get.call_count, 6)

    def test_slow_reader_stops(self):
        with patch.object(feed, "get") as get, \
             patch.object(feed, "clock", side_effect=[NOW, "2026-01-15T12:03:30Z"]), \
             patch.object(feed.time, "sleep"):
            with self.assertRaisesRegex(feed.Hold, "read_window"):
                feed.collect("both", 6)
            get.assert_not_called()

    def test_command(self):
        base = [sys.executable, "-IB", str(HERE / "feed.py"), "--capture", "--as-of", NOW]
        for packet in (b'{"private":"dont-echo"}', b"{", RAW):
            p = subprocess.run(base, input=packet, capture_output=True, timeout=5, check=False)
            self.assertEqual(p.returncode, 0 if packet == RAW else 2)
            self.assertNotIn(b"dont-echo", p.stdout)
            self.assertEqual(p.stderr, b"")
            out = json.loads(p.stdout)
            self.assertEqual(out["authorized_actions"], [])
            self.assertEqual(len(out["listings"]), 2 if packet == RAW else 0)


if __name__ == "__main__":
    unittest.main()
