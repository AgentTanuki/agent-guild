"""Compare both projections to explicit feasible vectors, including arbitrary lower bounds."""
from collections import defaultdict
import copy
import importlib.util
import itertools
import json
from pathlib import Path
import random
import unittest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("local_equal", HERE / "equality.py")
eq = importlib.util.module_from_spec(spec)
spec.loader.exec_module(eq)
SMALL = json.loads((HERE / "disclosure.json").read_bytes())


def expand(pieces):
    actual = []
    for p in pieces:
        lo, hi, step = (int(p[k]) for k in ("first", "last", "step"))
        if (lo > hi or step not in (1, 2) or (hi-lo) % step or lo == hi and step != 1
                or any(p[key] != str(int(p[key])) for key in ("first", "last", "step"))):
            raise ValueError("bad progression")
        actual.extend(range(lo, hi + 1, step))
    if actual != sorted(set(actual)):
        raise ValueError("overlap or disorder")
    return set(actual)


def oracle(boxes):
    n = len(boxes)
    names = "ABCDEFG"[:n]
    rows = defaultdict(list)
    for vector in itertools.product(*(range(a, b + 1) for a, b in boxes)):
        rows[sum(vector)].append(vector)
    count = 0
    for total, feasible in rows.items():
        branches = eq.branches(dict(zip(names, boxes)), total, ("A", "B"))
        combined = eq.other_total(dict(zip(names, boxes)), total, ("A", "B"))
        before_all = {v[2:] for v in feasible}
        if n > 2:
            if expand(combined["before"]) != {sum(v) for v in before_all}:
                raise ValueError("total before")
        elif combined is not None:
            raise ValueError("no unasked orders")
        for label, projected in branches.items():
            truths = [v for v in feasible if (v[0] == v[1]) == (label == "yes")]
            count += 1
            if bool(truths) != bool(projected):
                raise ValueError((boxes, total, label, "feasibility"))
            if n > 2:
                together = combined["branches"][label]
                if together["feasible"] != bool(truths):
                    raise ValueError("group feasibility")
                if truths:
                    remaining = expand(together["possible"])
                    lost = expand(together["excluded"])
                    after_all = {v[2:] for v in truths}
                    if (remaining != {sum(v) for v in after_all} or
                            lost != {sum(v) for v in before_all - after_all} or
                            {v for v in before_all if sum(v) in remaining} != after_all):
                        raise ValueError("joint projection")
            if not truths:
                continue
            for i, key in enumerate(names):
                expected = {v[i] for v in truths}
                before = {v[i] for v in feasible}
                pieces = projected[key]
                missing = eq._other_values((min(before), max(before)), pieces)
                if expand(pieces) != expected or expand(missing) != before - expected:
                    raise ValueError((boxes, total, label, key, projected, expected))
    return count


class Equality(unittest.TestCase):
    def test_all_small_integer_boxes(self):
        options = list(itertools.combinations_with_replacement(range(4), 2))
        examined = 0
        branches = 0
        for n in (2, 3, 4):
            for bounds in itertools.product(options, repeat=n):
                examined += 1
                branches += oracle(bounds)
        self.assertEqual(examined, 11100)
        print("exhaustive", examined, "branches", branches)

    def test_extra_rows(self):
        rng = random.Random(103)
        count = 0
        for _ in range(480):
            boxes = [tuple(sorted([rng.randrange(6), rng.randrange(6)]))
                     for _ in range(rng.randint(5, 7))]
            count += oracle(boxes)
        print("additional", 480, "branches", count)

    def test_hole_at_one(self):
        view = eq.preview(SMALL)
        self.assertEqual(view["decision"], "withhold_before_asking")
        self.assertEqual(view["other_orders_at_risk"], ["C"])
        self.assertEqual(expand(view["before"]["C"]), {0, 1, 2})
        for label, expected in [("yes", {0, 2}), ("no", {0, 1})]:
            arm = view["branches"][label]
            self.assertEqual(expand(arm["possible"]["C"]), expected)
            self.assertEqual(expand(arm["excluded"]["C"]), {0, 1, 2} - expected)
            self.assertEqual(arm["other_orders_narrowed"], ["C"])
            self.assertFalse(arm["newly_fixed"])
        self.assertFalse(any(view[k] for k in ("payment_authorized", "retry_authorized",
                                               "disclosure_authorized")))

    def test_prior_side_information(self):
        view = eq.preview(SMALL)
        report = dict(question_sha256=view["question_sha256"], order="C", units="1")
        other = eq.preview(dict(SMALL, reports=[report]))
        self.assertEqual(other["decision"], "review_required")
        self.assertEqual(other["branches"]["yes"], {"feasible": False})
        self.assertEqual(expand(other["branches"]["no"]["possible"]["C"]), {1})
        self.assertNotEqual(view["constraints_sha256"], other["constraints_sha256"])
        self.assertNotEqual(view["question_sha256"], eq.base.preview(SMALL)["question_sha256"])
        # Never reuse a pin from a different question or change meaning silently.
        report["question_sha256"] = eq.base.preview(SMALL)["question_sha256"]
        self.assertEqual(eq.evaluate(json.dumps(dict(SMALL, reports=[report])).encode())["reason"],
                         "different_question")

    def test_ignores_row_and_pair_order_but_binds_scope(self):
        doc = copy.deepcopy(SMALL)
        q = doc["question"]
        q["pair"].reverse()
        q["orders"] = dict(reversed(list(q["orders"].items())))
        self.assertEqual(eq.preview(doc), eq.preview(SMALL))
        q["batch_sha256"] = "0" * 64
        self.assertNotEqual(eq.preview(doc)["question_sha256"], eq.preview(SMALL)["question_sha256"])

    def test_large_exact_gap_and_free_fourth_row(self):
        k = 10**76
        d = copy.deepcopy(SMALL)
        d["question"].update(orders={c: str(k) for c in "ABC"}, transfers={"X": str(2*k), "Y": str(k)})
        view = eq.preview(d)["branches"]["yes"]
        self.assertEqual(view["possible"]["C"], [{"first": "0", "last": str(k), "step": "2"}])
        self.assertEqual(view["excluded"]["C"], [{"first": "1", "last": str(k-1), "step": "2"}])
        d["question"]["orders"]["D"] = "1"
        d["question"]["transfers"]["X"] = str(2*k + 1)
        before = eq.preview(d)
        self.assertEqual(before["branches"]["yes"]["possible"]["C"], before["before"]["C"])
        self.assertFalse(before["branches"]["yes"]["excluded"]["C"])
        self.assertIn("C", before["branches"]["no"]["other_orders_narrowed"])

    def test_unasked_pair_can_change_when_no_individual_range_does(self):
        # A+B+C+D=3 with 0..2 each. Both possible values of the
        # predicate preserve every individual value of C and D, but
        # not every combination. Never infer permission.
        d = copy.deepcopy(SMALL)
        d["question"].update(orders={k:"2" for k in "ABCD"}, transfers={"X":"5","Y":"3"})
        v = eq.preview(d)
        self.assertEqual(v["other_orders_at_risk"], [])
        self.assertEqual(v["decision"], "withhold_before_asking")
        self.assertTrue(v["joint_only"])
        self.assertFalse(v["disclosure_authorized"])
        self.assertEqual(v["scope"], "possible_values_in_selected_column")
        total = v["other_orders_combined"]
        self.assertEqual(expand(total["before"]), {0, 1, 2, 3})
        self.assertEqual(expand(total["branches"]["yes"]["possible"]), {1, 3})
        self.assertEqual(expand(total["branches"]["no"]["possible"]), {0, 1, 2})
        vectors = [r for r in itertools.product(range(3), repeat=4) if sum(r)==3]
        cd = {r[2:] for r in vectors}
        self.assertLess({r[2:] for r in vectors if r[0] == r[1]}, cd)
        self.assertLess({r[2:] for r in vectors if r[0] != r[1]}, cd)
        self.assertEqual({sum(r[2:]) for r in vectors if r[0] == r[1]}, {1,3})

    def test_rejects_unknown_constraints_and_actual_answers(self):
        for data in (b'{}', b'{"question":{},"question":{}}', b"NaN", b'\xff',
                     b"x" * (eq.base.LIMIT+1), json.dumps(dict(SMALL, answer=True)).encode(),
                     json.dumps(dict(SMALL, instrument="other")).encode()):
            v = eq.evaluate(data)
            self.assertEqual(v["decision"], "rejected")
            self.assertFalse(v["disclosure_authorized"])
            self.assertEqual(v["action"], "hold")


if __name__ == "__main__":
    unittest.main()
