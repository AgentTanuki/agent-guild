"""Check the integer feasibility screen against explicitly adding the missing shares."""
from functools import lru_cache
from itertools import permutations, product
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import unittest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("sample_window", HERE / "window.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def load(name="partial"):
    return m.parse((HERE / (name + ".json")).read_bytes())


@lru_cache(None)
def can_fill(residual, missing, open_set):
    if not missing:
        return not any(residual)
    if open_set and can_fill(residual, missing - 1, open_set):
        return True  # spend one row on another previously unseen transfer
    for i, free in enumerate(residual):
        for v in range(1, free + 1):
            other = residual[:i] + (free - v,) + residual[i + 1:]
            if can_fill(other, missing - 1, open_set):
                return True
    return False


class Window(unittest.TestCase):
    def check(self, example, finding):
        result = m.compare(example)
        self.assertEqual(result["finding"], finding)
        self.assertEqual(result["action"], "hold")
        self.assertEqual(result["authorized_actions"], [])
        return result

    def test_examples(self):
        a = self.check(load(), "incomplete_view")
        self.assertEqual((a["unseen_rows"], a["events_below_amount"]), (2, 1))
        self.assertEqual(a["events"][1]["difference"], "6")
        b = self.check(load("two-gaps"), "cannot_balance_as_stated")
        self.assertEqual(b["reasons"], ["too_few_unseen_rows"])
        self.check(load("all"), "visible_amounts_balance")

    def test_roster_is_explicit(self):
        q = dict(load("all"), total_rows=6)
        self.check(q, "incomplete_view")
        z = self.check(dict(q, roster="complete"), "cannot_balance_as_stated")
        self.assertEqual(z["reasons"], ["too_many_unseen_rows"])
        self.check(dict(q, total_rows=None), "row_count_unknown")
        self.check(dict(q, shares=[], total_rows=None), "row_count_unknown")

    def test_reject_visible_overpayment_even_on_partial_page(self):
        q = load()
        q["shares"][0][2] = "6"
        for count in (None, 3, 4, 6):
            row = self.check(dict(q, total_rows=count), "cannot_balance_as_stated")
            self.assertIn("visible_above_event", row["reasons"])

    def test_no_netting(self):
        q = dict(load(), total_rows=3)
        q["shares"][0][2] = "11"  # one event over by six, the other under by six
        self.assertEqual(sum(int(x[-1]) for x in q["events"]), sum(int(x[-1]) for x in q["shares"]))
        self.check(q, "cannot_balance_as_stated")

    def test_unknown_cardinality_and_missing_event(self):
        q = dict(load(), total_rows=None, events=[[1, "8"], [2, "10"], [3, "90"]])
        result = self.check(q, "row_count_unknown")
        self.assertEqual(result["events_below_amount"], 2)
        self.check(dict(q, total_rows=4), "cannot_balance_as_stated")
        self.check(dict(q, total_rows=5), "incomplete_view")
        self.check(dict(q, total_rows=2), "cannot_balance_as_stated")

    def test_order(self):
        q = load()
        for shares in permutations(q["shares"]):
            for events in permutations(q["events"]):
                self.assertEqual(m.compare(q), m.compare(dict(q, events=list(events), shares=list(shares))))

    def test_events_with_the_same_amount_are_distinct(self):
        q = dict(load(), events=[[1,"8"],[2,"8"]], shares=[[1,1,"8"],[2,1,"8"]], total_rows=2)
        self.assertEqual(len(self.check(q, "visible_amounts_balance")["events"]), 2)
        self.check(dict(q, events=[[1,"9"*36],[2,"8"]], total_rows=3), "incomplete_view")

    def test_bad_inputs(self):
        q = load()
        for updates in (dict(extra=1), dict(events=[]), dict(total_rows=True), dict(total_rows=-1),
                        dict(total_rows=2**53), dict(roster="assumed"), dict(events=q["events"] * 2),
                        dict(shares=q["shares"] * 2), dict(shares=[[3,1,"1"]]),
                        dict(shares=[[0,1,"3"]]), dict(shares=[[1,True,"1"]]),
                        dict(shares=[[1,0,"1"]]), dict(shares=[[1,"1","1"]]),
                        dict(shares=[[1,2,"5",False]]), dict(shares=q["shares"] * 2000)):
            with self.assertRaises(ValueError):
                m.compare(dict(q, **updates))
        for value in (0, 5, None, "0", "01", "-1", True, "1e3", "9"*37, "1.0", " 1", "1\n"):
            with self.assertRaises(ValueError):
                m.compare(dict(q, shares=[[1, 1, value]]))

    def test_cli(self):
        for data in (b'{}', b'{"x":0,"x":1}', b'\xff', b'[]', b'['*2000, b' '*1048577):
            r = subprocess.run([sys.executable, "-IB", "window.py"], cwd=HERE, input=data,
                               capture_output=True, timeout=15)
            self.assertEqual(r.returncode, 2)
            self.assertEqual(json.loads(r.stdout), dict(finding="invalid_input", schema=m.SCHEMA,
                                                        action="hold", authorized_actions=[]))

    def test_equivalence(self):
        tested = 0
        for size, limit in ((2, 4), (3, 3)):
            for targets in product(range(1, limit+1), repeat=size):
                events = [[i+1, str(v)] for i, v in enumerate(targets)]
                for observed in product(range(limit+2), repeat=size):
                    shares = [[i+1, 1, str(v)] for i, v in enumerate(observed) if v]
                    residual = tuple(t - u for t, u in zip(targets, observed))
                    for left, roster in product(range(size*limit+2), ("observed","complete")):
                        x = dict(schema=m.SCHEMA, events=events, shares=shares, roster=roster,
                                 total_rows=len(shares)+left)
                        possible = can_fill(residual, left, roster == "observed")
                        expected = ("cannot_balance_as_stated" if not possible else
                                    "incomplete_view" if left else "visible_amounts_balance")
                        self.check(x, expected)
                        tested += 1
        self.assertEqual(tested, 85770)
        print(tested, "cases")


if __name__ == "__main__":
    unittest.main()
