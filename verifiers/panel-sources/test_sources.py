"""Check the planner against an exhaustive reader with no matching algorithm."""
from itertools import product
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
from agentguild_panel_sources import VERSION, InvalidPanel, assess


def encoded(rows, target=2):
    return json.dumps({"version": VERSION, "required": target, "rows": [
        {"worker": i, "sources": row} for i, row in enumerate(rows, 1)
    ]}).encode()


def brute(rows, drop=0):
    best = 0
    for picks in product(*([0] + row for row in rows)):
        best = max(best, len(set(picks) - {0, drop}))
    return best


def floor(rows):
    return min(brute(rows, s) for s in {0, *(s for row in rows for s in row)})


class TestSources(unittest.TestCase):
    def verify_bound(self, rows, result):
        pairs = result["pairs"]
        n = result["matched"]
        self.assertEqual(len({w for w, _ in pairs}), n)
        self.assertEqual(len({s for _, s in pairs}), n)
        self.assertEqual(len(pairs), n)
        for w, s in pairs:
            self.assertIn(s, rows[w - 1])
        a, b = result["cover"]["workers"], result["cover"]["sources"]
        self.assertEqual(len(a) + len(b), n)
        for i, row in enumerate(rows, 1):
            self.assertTrue(i in a or set(row) <= set(b))
        for k in ("authorizes_contact", "authorizes_payment", "independence_verified",
                  "supports_claim_verified"):
            self.assertIs(result[k], False)

    def test_every_three_by_three_graph(self):
        for mask in range(512):
            rows = [[s + 1 for s in range(3) if mask & (1 << (3*w+s))] for w in range(3)]
            n, low = brute(rows), floor(rows)
            fixes = [floor([r + ([4] if w == i else []) for i, r in enumerate(rows)]) for w in range(3)]
            for q in (1, 2, 3):
                out = assess(encoded(rows, q))
                self.verify_bound(rows, out)
                self.assertEqual((out["matched"], out["minimum_after_one_source_loss"]), (n, low))
                self.assertEqual(out["missing_now"], max(q - n, 0))
                self.assertEqual(out["sources_that_break_met_target"],
                                 [s for s in (1, 2, 3) if n >= q > brute(rows, s)])
                self.assertEqual(out["one_new_source_options"],
                                 [w for w, k in enumerate(fixes, 1) if low < q <= k])
                x = out["additional_fresh_pairs_if_only_adding_workers"]
                self.assertGreaterEqual(low if x == 0 else min(n + x - 1, low + x), q)
                if x:
                    self.assertLess(low if x == 1 else min(n + x - 2, low + x - 1), q)

    def test_examples(self):
        cases = json.loads(Path(__file__).with_name("cases.json").read_bytes())
        for v in cases:
            out = assess(json.dumps(v["input"]).encode())
            self.assertEqual(out, v["output"])
        self.assertEqual([c["output"]["one_new_source_options"] for c in cases], [[1, 2], [1, 2], []])
        self.assertEqual([c["output"]["minimum_after_one_source_loss"] for c in cases], [1, 1, 2])

    def test_singletons(self):
        self.assertEqual(assess(encoded([[]], 1))["missing_now"], 1)
        self.assertEqual(assess(encoded([[3]], 1))["one_new_source_options"], [1])
        self.assertEqual(assess(encoded([[4, 3]], 1))["action"], "no_gap_under_one_source_loss")
        self.assertEqual(assess(encoded([[6]], 2))["action"], "more_support_needed")

    def test_cannot_fix_two_separate_dependencies_with_one_extra_reference(self):
        result = assess(encoded([[1], [2]]))
        self.assertEqual(result["action"], "no_single_existing_worker_repair")
        self.assertEqual(result["one_new_source_options"], [])
        self.assertEqual(result["additional_fresh_pairs_if_only_adding_workers"], 1)

    def test_order_duplicates_and_local_ids(self):
        data = json.loads(encoded([[3, 1], [3], [2]], 3))
        data["rows"][0]["worker"] = 65535
        a = assess(json.dumps(data).encode())
        data["rows"].reverse()
        data["rows"][-1]["sources"] = [1, 3, 1, 1]
        self.assertEqual(assess(json.dumps(data).encode()), a)
        self.assertIn(65535, [w for w, s in a["pairs"]])

    def test_strict_domain(self):
        for v in (True, False, 0, -1, 65536, 1.0, None, "1", [], {}):
            for x in (encoded([[v]]), encoded([[1]], v)):
                with self.assertRaises(InvalidPanel):
                    assess(x)
        for bad in (b"[]", b"", "{}", b"\xff", b"["*1500, b"x"*65537,
                    encoded([[1]]).replace(b'"required"', b'"required":2,"required"'),
                    encoded([[1]]).replace(b'"worker"', b'"worker":1,"worker"'),
                    encoded([[1]]).replace(b'"sources"', b'"url":"a","sources"'),
                    encoded([[1], [2]]).replace(b'"worker": 2', b'"worker": 1'),
                    encoded([[1]]).replace(b'"worker": 1', b'"worker": true'),
                    encoded([[1]]).replace(b'/v1', b'/v2'), encoded([[1]], 33),
                    encoded([]), encoded([[]]*33), encoded([[1]*257]),
                    encoded([list(range(1,257)), [257]]), encoded(["invalid"])):
            with self.assertRaises(InvalidPanel):
                assess(bad)

    def test_limit(self):
        rows = [list(range(1,257))] * 32
        r = assess(encoded(rows, 32))
        self.verify_bound(rows, r)
        self.assertEqual(r["minimum_after_one_source_loss"], 32)


if __name__ == "__main__":
    unittest.main()
