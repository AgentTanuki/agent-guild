from itertools import permutations
import json
from pathlib import Path
import subprocess
import sys
import unittest

from example import case, examples, ag, inputs, run, NOW, START, END


class JobScreen(unittest.TestCase):
    def blocked(self, doc, reason, now=NOW):
        r = run(doc, now)
        self.assertIn(reason, r["blockers"])
        self.assertFalse(r["review_candidate"])
        self.assertEqual((r["decision"], r["authorized_actions"]), ("hold", []))
        self.assertFalse(r["funding_verified"])
        self.assertIsNone(r["income_atomic"])
        self.assertIsNone(r["actionable_jobs"])
        return r

    def test_positive_only_for_review(self):
        r = run(case())
        self.assertEqual((r["review_candidate"], r["source_atomic"]), (True, "3000000"))
        self.assertFalse(r["settlement_confirmed"])
        self.assertEqual((r["decision"], r["authorized_actions"]), ("hold", []))
        self.assertIsNone(r["income_atomic"])
        self.assertIsNone(r["actionable_jobs"])

    def test_directory_copies_dont_raise_work_count(self):
        d = case(True)
        items = d["directory"]
        for row in permutations([*items, dict(items[0], id="third")]):
            r = self.blocked(dict(d, directory=list(row)), "human_only")
            self.assertEqual((r["normalized_jobs"], r["directory_rows"]), (1, 3))
            self.assertIn("multiple_listings_one_job", r["warnings"])
            self.assertIn("mixed_verification", r["warnings"])
            self.assertIn("mixed_currency", r["warnings"])
            self.assertIn("deadline_passed", r["blockers"])

    def test_repeat_listing(self):
        d = case()
        d["directory"] *= 3
        self.assertEqual(run(d), run(case()))

    def test_changed_listing(self):
        d = case()
        d["directory"].append(dict(d["directory"][0], verification="escrow"))
        self.blocked(d, "changed_listing")

    def test_venue_label_cannot_override_access(self):
        d = case(True)
        d["source"]["deadline"] = END
        for q in d["directory"]:
            q["verification"] = "tx"
        r = self.blocked(d, "human_only")
        self.assertIn("agent_label_conflict", r["warnings"])

    def test_pool_not_personal_fee(self):
        d = case(True)
        for access in ("AGENT_ALLOWED", "AGENT_ONLY"):
            d["source"].update(agentAccess=access, deadline=END)
            r = self.blocked(d, "pool_not_worker_fee")
            self.assertNotIn("human_only", r["blockers"])
            self.assertIsNone(r["source_atomic"])

    def test_unknown_access(self):
        for val in (None, "", "agent_allowed", True, 1, "AGENT_ALLOWED "):
            d = case(True)
            d["source"]["agentAccess"] = val
            self.blocked(d, "access_unknown")

    def test_venue_status(self):
        for key, v in (("status", "EXPIRED"), ("isPrivate", True), ("isPublished", False),
                       ("isPreview", True), ("isWinnersAnnounced", True)):
            d = case(True)
            d["source"][key] = v
            self.blocked(d, "not_open_public")

    def test_owner_label(self):
        d = case()
        for label in ("human", "service", None, "Agent"):
            d["source"]["creator_kind"] = label
            self.blocked(d, "no_agent_buyer_label")

    def test_claimed(self):
        for k, v in (("claimable", False), ("claimed_at", START), ("status", "submitted")):
            d = case()
            d["source"][k] = v
            self.blocked(d, "not_claimable")

    def test_unknown_age(self):
        for date in (None, 0, True, NOW.replace("Z", ""), "2026-02-29T12:00:00Z",
                     "2026-12-16T23:59:60Z", NOW.replace("Z", "+00:00"), "2026-12-16"):
            self.blocked(case(), "utc_time", date)

    def test_observation_boundary(self):
        d = case()
        self.assertTrue(run(d, "2026-12-16T21:00:30Z")["review_candidate"])
        self.blocked(d, "stale_source", "2026-12-16T21:00:30.000001Z")
        self.blocked(d, "future_source", "2026-12-16T20:59:29.999999Z")

    def test_age_limit(self):
        for bad in (True, 0, -1, 86401):
            d = case()
            d["scope"]["maximum_age_seconds"] = bad
            self.blocked(d, "age_limit")

    def test_deadline(self):
        d = case()
        d["source"]["deadline"] = NOW
        self.blocked(d, "deadline_passed")
        self.assertTrue(run(d, "2026-12-16T20:59:59.999999Z")["review_candidate"])
        d["source"]["deadline"] = None
        self.blocked(d, "unknown_deadline")

    def test_display_atomic(self):
        r = examples()["units"]
        self.assertEqual(r["warnings"], ["atomic_as_display", "currency_mismatch"])
        self.assertEqual(r["blockers"], ["below_floor"])
        self.assertEqual(r["source_atomic"], "250000")

    def test_source_cross_check(self):
        for key, v in (("amount_display", "3000000"), ("amount_atomic", "3")):
            d = case()
            d["source"]["bounty"][key] = v
            self.blocked(d, "source_unit_conflict")
        d = case()
        d["source"]["bounty_amount"] = "3"
        self.blocked(d, "source_unit_conflict")

    def test_wrong_asset_or_network(self):
        for key, v in (("token", "USDC.e"), ("network", "eip155:1")):
            d = case()
            d["source"]["bounty"][key] = v
            self.blocked(d, "unsupported_asset")
            d["source"]["bounty_"+key] = v
            self.blocked(d, "unsupported_asset")

    def test_no_currency_conversion(self):
        d = case()
        d["directory"][0]["currency"] = "USD"
        r = self.blocked(d, "resolve_listing_disagreement")
        self.assertIn("currency_mismatch", r["warnings"])

    def test_matching_value_outside_range(self):
        d = case()
        d["directory"][0].update(budget_min="1", budget_max="2.999999")
        r = self.blocked(d, "resolve_listing_disagreement")
        self.assertIn("display_outside_range", r["warnings"])

    def test_invalid_decimals(self):
        for s in ("", "+3", "03", "3.", "3.0000000", "３", "3e0", True, -1, None):
            d = case()
            d["source"]["bounty"]["amount_display"] = s
            self.blocked(d, "display_units")

    def test_atomic_bounds(self):
        for v in (True, "１", "000", "2.4", "9"*25, -1, 2):
            d = case()
            d["scope"]["minimum_usdc_atomic"] = v
            self.blocked(d, "atomic_units")
        d = case()
        d["scope"]["minimum_usdc_atomic"] = "0"
        self.blocked(d, "minimum")

    def test_big_integer(self):
        d = case()
        n = "9007199254740993"
        d["scope"]["minimum_usdc_atomic"] = n
        d["source"]["bounty_amount"] = n
        d["source"]["bounty"].update(amount_atomic=n, amount_display="9007199254.740993")
        d["directory"][0].update(budget_min="3", budget_max="9007199255")
        self.assertTrue(run(d)["review_candidate"])
        d["scope"]["minimum_usdc_atomic"] = "9007199254740994"
        self.blocked(d, "below_floor")

    def test_directory_order(self):
        d = case()
        d["directory"][0]["budget_min"] = "4"
        self.blocked(d, "budget_order")

    def test_eligibility_gate(self):
        d = case()
        d["directory"][0]["agent_eligible"] = False
        self.blocked(d, "eligibility_disputed")
        d["directory"][0]["agent_eligible"] = 1
        self.blocked(d, "listing_label")

    def test_job_id_and_slug(self):
        for pool, key in ((False, "task_id"), (True, "id"), (True, "slug")):
            d = case(pool)
            d["source"][key] = "different"
            self.blocked(d, "wrong_job")
        d = case()
        d["directory"][0]["source_key"] = "other"
        self.blocked(d, "listing_key")

    def test_bad_scope(self):
        for k, v in (("job_id", "different"), ("source_key", "wrong"), ("schema", "maybe"),
                     ("venue", "unknown"), ("job_id", "://job")):
            d = case()
            d["scope"][k] = v
            self.blocked(d, "job_scope")

    def test_missing_source(self):
        self.blocked(dict(case(), source=None), "missing_source")

    def test_pin(self):
        d = case()
        pin = ag.digest(d["scope"])
        d["scope"]["minimum_usdc_atomic"] = "1"
        for bad in (pin, "0"*64, None):
            self.assertEqual(ag.screen(ag.canon(d), bad, NOW)["blockers"], ["wrong_scope"])

    def test_listing_count(self):
        self.blocked(dict(case(), directory=[]), "listing_count")
        self.blocked(dict(case(), directory=case()["directory"]*65), "listing_count")

    def test_referrals_are_never_returned(self):
        scope, rows, page = inputs()
        rows[0]["referral_url"] = "sensitive"
        page["task"]["private"] = "secret"
        out = ag.project(scope, rows, page, START)
        self.assertEqual(out, case())
        out["directory"][0]["referral_url"] = "secret"
        self.assertNotIn("secret", str(self.blocked(out, "shape")))

    def test_projection_requires_exact_keys(self):
        scope, rows, page = inputs(True)
        rows[0]["url"] += "?ref=some"
        with self.assertRaises(ag.Hold):
            ag.project(scope, rows, page, START)
        scope, rows, page = inputs()
        rows[0]["id"] += "x"
        with self.assertRaises(ag.Hold):
            ag.project(scope, rows, page, START)
        with self.assertRaises(ag.Hold):
            ag.project(scope, inputs()[1], dict(page, ok=False), START)

    def test_projection_cannot_assume_claimable(self):
        scope, rows, page = inputs()
        del page["task"]["claimable"]
        with self.assertRaises(ag.Hold):
            ag.project(scope, rows, page, START)

    def test_bad_json(self):
        doc = case()
        pin = ag.digest(doc["scope"])
        for data in (b"{}", b"[1.2]", b'{"x":true,"x":false}', b"\xff", b"x"*131073,
                     b"[NaN]", b"["*2000, b"9"*4500, None):
            r = ag.screen(data, pin, NOW)
            self.assertFalse(r["review_candidate"])
            self.assertIsNone(r["income_atomic"])

    def test_command(self):
        cmd = [sys.executable, "-B", str(Path(__file__).with_name("read.py"))]
        d = case()
        pin = ag.digest(d["scope"])
        for args, status in (([], 1), ([pin, NOW], 0), ([pin, END], 1)):
            r = subprocess.run(cmd+args, input=ag.canon(d), capture_output=True, timeout=10)
            self.assertEqual(r.returncode, status)
            self.assertEqual(json.loads(r.stdout)["authorized_actions"], [])


if __name__ == "__main__":
    unittest.main()
