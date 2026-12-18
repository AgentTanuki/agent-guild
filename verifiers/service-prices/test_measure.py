import importlib.util
from decimal import Decimal as D
from itertools import product
from pathlib import Path
import unittest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("prices", HERE / "measure.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)


class FloorTests(unittest.TestCase):
    def test_all_cohorts_up_to_four_by_four(self):
        cases = matrices = 0
        for n, length in product(range(1, 5), repeat=2):
            patterns = list(product(range(2), repeat=length))
            exact = {}
            for table in product(patterns, repeat=n):
                matrices += 1
                counts = tuple(map(sum, zip(*table)))
                repeats = sum(sum(row) >= 2 for row in table)
                exact[counts] = min(repeats, exact.get(counts, n))
            for counts, minimum in exact.items():
                cases += 1
                result = tool.return_floor(n, list(counts))
                self.assertEqual(result["min_returning_addresses"], minimum)
                proof = result["witness"]
                if not minimum:
                    self.assertIsNone(proof)
                else:
                    k = proof["busiest_days"]
                    visits = sum(sorted(counts, reverse=True)[:k])
                    self.assertEqual(proof["appearances"], visits)
                    self.assertEqual(proof["capacity_with_one_fewer"], n + (k-1)*(minimum-1))
                    self.assertGreater(visits, proof["capacity_with_one_fewer"])
        self.assertEqual((matrices, cases), (74954, 1270))

    def test_crowded_dates(self):
        result = tool.parse(b'{"unique":5,"days":[1,5,0,5,null]}')
        self.assertEqual(result["min_returning_addresses"], 5)
        self.assertEqual(result["missing_days"], 1)
        self.assertEqual(result["witness"]["busiest_days"], 2)
        self.assertFalse(result["identifies_a_customer"])

    def test_no_evidence_of_return(self):
        for n, counts in ((0, [0, 0]), (20, [2, 5, 13]), (27, [27, None]), (4, [2])):
            self.assertEqual(tool.return_floor(n, counts)["min_returning_addresses"], 0)

    def test_permutations_and_missing_dates(self):
        for counts in ([2, 4, 6], [4, 6, 2], [None, 2, 6, 4], [4, 0, 6, 2]):
            self.assertEqual(tool.return_floor(7, list(counts))["min_returning_addresses"], 3)

    def test_large_counts(self):
        n = 10**12
        self.assertEqual(tool.return_floor(n, [n]*366)["min_returning_addresses"], n)

    def test_reject_incoherent_daily_counts(self):
        for vector in ([], [None], [-1], [0.2], ["1"], [False], [6], [1]*367, {}, "1", None):
            with self.assertRaises(ValueError):
                tool.return_floor(5, vector)

    def test_reject_bad_unique_counts(self):
        for n in ("1", -1, True, None, 1.0, 10**12+1):
            with self.assertRaises(ValueError):
                tool.return_floor(n, [1])

    def test_reject_duplicate_labels_and_private_fields(self):
        for value in (b'{"unique":1,"unique":2,"days":[1]}', b'{"days":[1],"unique":1,"id":"ignored"}',
                      b'[]', b'{"unique":0}', b'{}', b' ' * 20000, b'\xff',
                      b'{"unique":1,"days":[NaN]}', b'{"unique":1,"days":[Infinity]}'):
            with self.assertRaises(ValueError):
                tool.parse(value)


def example(**updates):
    return {**dict(volume=D(1), unique=10, top1=D(".2"), top3=D(".5"), shared=False,
                   minimum=D(".10"), median=D(".01")), **updates}


class PriceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = (HERE / "snapshot.json").read_bytes()
        cls.data = tool.compare(cls.raw)

    def test_pin(self):
        with self.assertRaises(ValueError):
            tool.compare(self.raw + b" ")

    def test_boundaries(self):
        group = [example(), example(minimum=D("0"), median=D(".100001")),
                 example(minimum=D(".100001"), median=D(".100001"))]
        d = tool.summary(group)
        self.assertEqual(d["above_ten_cents"], dict(both=1, minimum_only=0, median_only=1, neither=1))
        self.assertEqual(d["at_most_one_cent"], dict(both=0, minimum_only=1, median_only=1, neither=1))
        self.assertEqual(d["minimum"]["group_volume_usd"], "1.00")

    def test_missing_fields_are_not_free(self):
        d = tool.summary([example(minimum=None), example(median=None)])
        self.assertEqual((d["pairs"], d["omitted"]), (0, 2))
        self.assertIsNone(d["minimum"]["median"])
        self.assertEqual(d["settlement"]["at_most_one_cent"], 0)
        self.assertEqual(d["paired_volume_usd"], "0.00")

    def test_eligibility(self):
        self.assertTrue(tool.passes(example(unique=5, top1=D(".4999"))))
        for row in (example(volume=0), example(volume=None), example(unique=4), example(unique=None),
                    example(top1=None), example(top1=D(".5")), example(shared=True), example(shared=None)):
            self.assertFalse(tool.passes(row))

    def test_stricter_rule(self):
        self.assertTrue(tool.passes(example(), True))
        for row in (example(unique=9), example(top1=D(".25")), example(top3=D(".75")), example(top3=None)):
            self.assertTrue(tool.passes(row))
            self.assertFalse(tool.passes(row, True))

    def test_reproduction(self):
        d = self.data
        self.assertEqual([d[k] for k in ("listed", "unmeasured", "positive")], [1834, 23, 1241])
        a, b = d["base"], d["strict"]
        self.assertEqual((a["screened"], a["pairs"], b["pairs"]), (400, 399, 64))
        self.assertEqual(a["above_ten_cents"], dict(both=3, minimum_only=5, median_only=3, neither=388))
        self.assertEqual(b["above_ten_cents"], dict(both=2, minimum_only=0, median_only=0, neither=62))
        self.assertEqual(a["at_most_one_cent"], dict(both=314, minimum_only=20, median_only=18, neither=47))
        self.assertEqual(a["paired_volume_usd"], "131496.86")
        self.assertEqual(a["settlement"]["group_volume_usd"], "2670.91")
        self.assertEqual(a["minimum"]["group_volume_usd"], "13158.38")
        self.assertEqual(b["screened_volume_usd"], "115546.10")

    def test_scope(self):
        high = self.data["either_above_ten_cents"]
        self.assertEqual(len(high), 11)
        self.assertEqual({k: v["returns"]["min_returning_addresses"]
                          for k, v in high.items() if not v["excluded"]},
                         {"automaton-colony-flash-audit": 0, "cheaptokens": 8, "cult-os-developer-tools": 2,
                          "leftclaw-services": 1, "nohumans-directory": 1})
        for k, v in high.items():
            self.assertEqual("returns" in v, not v["excluded"])
        self.assertEqual(high["cheaptokens"]["ten_percent_more"], 7)
        self.assertEqual(high["cheaptokens"]["drop_edge_dates"], 8)
        self.assertEqual(high["cheaptokens"]["returns"]["witness"],
                         dict(busiest_days=14, appearances=136, capacity_with_one_fewer=135))


if __name__ == "__main__":
    unittest.main()
