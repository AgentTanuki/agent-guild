"""Run locally with python3 -IB test_repeat.py. All fixtures are fictional."""
from collections import Counter
from copy import deepcopy
from itertools import permutations, product
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import unittest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("returning", HERE / "repeat.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)
EXAMPLE = json.loads((HERE / "example.json").read_bytes())
BASIC = "exclude_receipted_tests_and_self"
STRICT = "also_exclude_sender_matches"
RULE = "two_payers_each_on_two_current_dates"


def cli(data):
    return subprocess.run([sys.executable, "-IB", str(HERE / "repeat.py")],
                          input=data, capture_output=True, timeout=5)


def event(index, payer="a", day="2026-12-01", **kwargs):
    return dict(EXAMPLE["rows"][0], event="tx:" + str(index), payer=payer, day=day, **kwargs)


class TestRepeat(unittest.TestCase):
    def test_example(self):
        out = tool.compare(EXAMPLE)
        self.assertEqual(out["copies_ignored"], 1)
        self.assertEqual(out["other_operations"], 1)
        self.assertEqual(out[STRICT]["current"]["multiple_events"], 2)
        self.assertEqual(out[STRICT]["current"]["multiple_utc_days"], 1)
        self.assertEqual(out[STRICT]["seen_in_both"], 1)
        self.assertEqual(out[STRICT][RULE], "below_threshold")
        self.assertEqual(out[BASIC][RULE], "observed")
        self.assertIsNone(out["first_ever_payers"])
        self.assertIsNone(out["independent_customers"])
        self.assertFalse(out["authorizes_spend"])

    def test_empty_sample(self):
        for key, val in (("coverage", "sample"), ("unresolved", 2)):
            out = tool.compare(dict(EXAMPLE, rows=[], **{key: val}))
            self.assertEqual(out[BASIC][RULE], "unknown")
            self.assertFalse(out["complete_as_declared"])

    def test_positive_sample_still_partial(self):
        out = tool.compare(dict(EXAMPLE, coverage="sample"))
        self.assertEqual(out[BASIC][RULE], "observed")
        self.assertEqual(out[STRICT][RULE], "unknown")
        self.assertFalse(out["complete_as_declared"])

    def test_windows(self):
        packet = dict(EXAMPLE, rows=[event(i, day=d) for i, d in enumerate(
            ["2026-10-22", "2026-11-20", "2026-11-21", "2026-12-20"])])
        r = tool.compare(packet)[STRICT]
        self.assertEqual(r["previous"]["events"], r["current"]["events"])
        self.assertEqual(r["seen_in_both"], 1)
        self.assertEqual(r["current"]["multiple_utc_days"], 1)

    def test_outside_or_invalid_date(self):
        for day in ("2026-10-21", "2026-12-21", "2026-11-31", "2026-12-09T00:00:00Z", "20261201"):
            with self.assertRaises(ValueError):
                tool.compare(dict(EXAMPLE, rows=[event(1, day=day)]))

    def test_leap_day(self):
        d = tool.compare(dict(EXAMPLE, days=1, until="2024-03-01",
                              rows=[event(1, day="2024-02-29")]))
        self.assertEqual(d["current_from_utc"], "2024-02-29")
        self.assertEqual(d[STRICT]["current"]["events"], 1)

    def test_different_events_same_transaction(self):
        d = tool.compare(dict(EXAMPLE, rows=[event(1), event(2), event(2)]))
        self.assertEqual(d[BASIC]["current"]["events"], 2)
        self.assertEqual(d[BASIC]["current"]["multiple_utc_days"], 0)
        self.assertEqual(d["copies_ignored"], 1)

    def test_conflicts_even_in_another_operation(self):
        for patch in (dict(operation="lookup"), dict(payer="b"),
                      dict(evidence="first_party"), dict(day="2026-12-14")):
            with self.assertRaises(ValueError):
                tool.compare(dict(EXAMPLE, rows=[event(1), event(1, **patch)]))

    def test_bad_input(self):
        for key, values in {
                "days": [None, 0, 367, True, 3.0], "until": ["tomorrow", "2026", "0001-01-01"],
                "scope": ["other", "A", ""], "unresolved": [False, -2],
                "coverage": ["yes", "claimed"], "operation": ["", "buy or sell", "#"],
                "schema": ["v2"], "rows": [None, {}, [event(2)] * (tool.MAX_ROWS + 1)]}.items():
            for value in values:
                with self.assertRaises((ValueError, OverflowError)):
                    tool.compare(dict(EXAMPLE, **{key: value}))
        for patch in ({"name": "alice"}, {"evidence": "verified"}, {"payer": "UPPER"},
                      {"event": ""}, {"scope": "wrong"}, {"payer": None}, {"operation": "a/b"}):
            with self.assertRaises(ValueError):
                tool.compare(dict(EXAMPLE, rows=[dict(event(1), **patch)]))

    def test_missing_fields(self):
        for key in EXAMPLE:
            d = deepcopy(EXAMPLE)
            del d[key]
            with self.assertRaises(ValueError):
                tool.compare(d)
        for key in EXAMPLE["rows"][0]:
            d = deepcopy(EXAMPLE)
            del d["rows"][0][key]
            with self.assertRaises(ValueError):
                tool.compare(d)

    def test_shuffled(self):
        rows = [event(1), event(1), event(2, "b"), event(3, "a", "2026-12-02")]
        target = tool.compare(dict(EXAMPLE, rows=rows))
        for order in permutations(rows):
            self.assertEqual(tool.compare(dict(EXAMPLE, rows=list(order))), target)

    def test_identical_counts_different_members(self):
        a = dict(EXAMPLE, rows=[event(0), event(1, "b"), event(2, "c"),
                                event(3, "d", evidence="test_receipt")])
        b = deepcopy(a)
        b["rows"][0]["evidence"], b["rows"][3]["evidence"] = "test_receipt", "unlabelled"
        self.assertEqual(tool.compare(a), tool.compare(b))
        self.assertEqual(tool.changes(a, b)[STRICT], {
            "same_counts": True, "one_event_overlap": 2,
            "one_event_removed": 1, "one_event_added": 1})

    def test_invalid_join(self):
        a = dict(EXAMPLE, rows=[event(1), event(2)])
        for b in (dict(a, rows=[event(1)]), dict(a, rows=[event(1), event(2, "b")]),
                  dict(a, days=29), dict(a, operation="lookup")):
            with self.assertRaises(ValueError):
                tool.changes(a, b)

    def test_same_five_different_returns(self):
        def check(keys):
            packet = dict(EXAMPLE, rows=[event(i, p) for i, p in enumerate(keys)])
            return tool.compare(packet)[STRICT]["current"]
        x, y = check("aaaabcde"), check("aabbccde")
        self.assertEqual((x["events"], x["distinct_payers"]), (y["events"], y["distinct_payers"]))
        self.assertEqual((x["multiple_events"], y["multiple_events"]), (1, 3))
        self.assertEqual(x["multiple_utc_days"] + y["multiple_utc_days"], 0)

    def test_enumerated_combinations(self):
        dates = ("2026-11-01", "2026-11-22", "2026-11-23")
        # Every possible set of occupied days for three local keys.
        for bits in product((False, True), repeat=9):
            rows = [event(i, "abc"[i // 3], dates[i % 3]) for i, bit in enumerate(bits) if bit]
            counts = Counter(i // 3 for i, bit in enumerate(bits) if bit and i % 3)
            repeats = sum(v == 2 for v in counts.values())
            q = tool.compare(dict(EXAMPLE, rows=rows))[STRICT]
            self.assertEqual(q["current"]["multiple_utc_days"], repeats)
            self.assertEqual(q["seen_in_both"], sum(bits[i * 3] for i in counts))
            self.assertEqual(q[RULE] == "observed", repeats >= 2)

    def test_cli(self):
        result = cli(json.dumps(EXAMPLE).encode())
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout), tool.compare(EXAMPLE))
        self.assertEqual(result.stderr, b"")
        for fragment in (b"buyer-", b"batch", b"extract", b"example"):
            self.assertNotIn(fragment, result.stdout)

    def test_cli_rejects_duplicates_and_redacts(self):
        ok = json.dumps(EXAMPLE).encode()
        for value in (b'{"scope":"private",'+ok[1:], b"private",
                      b"\xff", b" " * (tool.MAX_BYTES + 1) + ok):
            result = cli(value)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(json.loads(result.stdout), {
                "error": "invalid_or_conflicting_input", "authorizes_spend": False})
            self.assertEqual(result.stderr, b"")


if __name__ == "__main__":
    unittest.main()
