"""A separate exhaustive oracle for disclosure before the answer is known."""
from collections import defaultdict
import copy
import importlib.util
from itertools import product
import json
from pathlib import Path
import random
import subprocess
import sys
import unittest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("examples", HERE / "test_check.py")
tools = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tools)
c = tools.c
PIN = "3a4151737e28e3cb9c3064605c050a8ed3ca0c4039642b2dc6fb2421d961733d"


def case():
    return tools.example("disclosure")


def run(q):
    return c.evaluate(json.dumps(q).encode(), disclosure=True)


def support(values):
    ranges = []
    for n in sorted(set(values)):
        if not ranges or int(ranges[-1][1]) + 1 != n:
            ranges.append([str(n), str(n)])
        else:
            ranges[-1][1] = str(n)
    return ranges


class Disclosure(unittest.TestCase):
    def verify(self, q, columns):
        """Compare every consequence with independent enumeration."""
        got = run(q)
        basic = c.solve(q)
        self.assertEqual(got["question_sha256"], basic["question_sha256"])
        self.assertEqual(got["constraints_sha256"], basic["constraints_sha256"])
        self.assertEqual(got["decision"], basic["decision"])
        self.assertIs(got["disclosure_authorized"], False)
        self.assertFalse(got["payment_authorized"] or got["retry_authorized"])
        self.assertEqual(got["action"], "hold")
        names = sorted(q["question"]["orders"])
        pair = sorted(q["question"]["pair"])
        self.assertEqual(got["ordered_pair"], pair)
        idx = [names.index(k) for k in pair]
        by_code = defaultdict(set)
        for v in columns:
            by_code["".join("1" if v[j] else "0" for j in idx)].add(v)
        full = {k: {v[i] for v in columns} for i, k in enumerate(names)}
        checked = 0

        def compare(branch, selected):
            nonlocal checked
            checked += 1
            self.assertEqual(branch["column_vectors"], str(len(selected)))
            self.assertEqual(branch["feasible"], bool(selected))
            if not selected:
                self.assertEqual(branch, {"feasible": False, "column_vectors": "0"})
                return
            after = {k: {v[i] for v in selected} for i, k in enumerate(names)}
            self.assertEqual(branch["ranges"], {k: support(after[k]) for k in names})
            old = [k for k in names if len(full[k]) == 1]
            fixed = [k for k in names if len(after[k]) == 1 and k not in old]
            limited = [k for k in names if 1 < len(after[k]) < len(full[k])]
            self.assertEqual(branch["already_fixed"], old)
            self.assertEqual(branch["newly_fixed"], fixed)
            self.assertEqual(branch["narrowed_but_open"], limited)
            self.assertEqual(branch["other_orders_newly_fixed"], [k for k in fixed if k not in pair])
            self.assertEqual(branch["other_orders_narrowed_but_open"], [k for k in limited if k not in pair])
            self.assertEqual(branch["entire_column_fixed"], len(selected) == 1)

        compare(got["before"], columns)
        compare(got["joint"]["yes"], by_code["11"])
        compare(got["joint"]["no"], columns - by_code["11"])
        for bits in ("00", "01", "10", "11"):
            compare(got["both_bits"][bits], by_code[bits])
        for k, i in zip(pair, idx):
            compare(got["individual"][k]["yes"], {v for v in columns if v[i] > 0})
            compare(got["individual"][k]["no"], {v for v in columns if v[i] == 0})
        self.assertEqual(got["joint_can_fix_column"], len(columns) > 1 and
                         (len(by_code["11"]) == 1 or len(columns - by_code["11"]) == 1))
        return checked

    def test_complete_tables(self):
        groups = defaultdict(set)
        tables = 0
        for total in range(7):
            for key, column in tools.tables(total):
                groups[key].add(column)
                tables += 1
        self.assertEqual((tables, len(groups)), (5005, 1596))
        calls = branches = 0
        for (rows, transfers), vectors in groups.items():
            q = tools.ask(rows, transfers)
            pin = c.solve(q)["question_sha256"]
            branches += self.verify(q, vectors)
            calls += 1
            for i, k in enumerate("ABC"):
                for value in (True, False):
                    selected = {v for v in vectors if (v[i] > 0) == value}
                    new = tools.with_reports(q, tools.report(k, value, pin))
                    if selected:
                        branches += self.verify(new, selected)
                        calls += 1
                    else:
                        self.assertEqual(run(new)["reason"], "inconsistent_reports")
        self.assertEqual(branches, calls * 11)
        print(f"{tables} complete tables, {len(groups)} margin pairs, {calls} requests, {branches} branches")

    def test_several_previous_disclosures(self):
        rng = random.Random(20261219)
        for _ in range(600):
            n = rng.randint(2, 6)
            names = list("ABCDEF"[:n])
            bounds = [rng.randrange(5) for _ in names]
            example = [rng.randint(0, hi) for hi in bounds]
            q = case()
            q["question"].update(orders=dict(zip(names, map(str, bounds))),
                                 transfers={"X": str(sum(bounds)-sum(example)), "Y": str(sum(example))},
                                 pair=rng.sample(names, 2))
            pin = c.solve(q)["question_sha256"]
            vectors = {v for v in product(*(range(x+1) for x in bounds)) if sum(v) == sum(example)}
            for i in rng.choices(range(n), k=rng.randrange(6)):
                exact = bool(rng.randrange(2))
                fact = example[i] if exact else bool(example[i])
                q["reports"].append(tools.report(names[i], fact, pin))
                vectors = {v for v in vectors if (v[i] if exact else bool(v[i])) == fact}
            self.assertEqual(self.verify(q, vectors), 11)
            prior = run(q)
            q["reports"].reverse()
            q["question"]["pair"].reverse()
            self.assertEqual(prior, run(q))

    def test_three_order_counterexample(self):
        got = run(case())
        self.assertEqual(got["question_sha256"], PIN)
        self.assertEqual(got["before"]["column_vectors"], "6")
        self.assertEqual(got["joint"]["yes"]["column_vectors"], "1")
        self.assertEqual(got["joint"]["no"]["column_vectors"], "5")
        self.assertEqual(got["joint"]["yes"]["other_orders_newly_fixed"], ["C"])
        self.assertTrue(got["joint_can_fix_column"])
        self.assertEqual(got["joint_can_fix_other_orders"], ["C"])
        self.assertEqual(got["joint"]["no"]["ranges"], got["before"]["ranges"])
        self.assertEqual(got["joint"]["yes"]["ranges"]["C"], [["0", "0"]])
        for k in "AB":
            self.assertEqual(got["individual"][k]["no"]["ranges"]["C"], [["0","2"]])
        self.assertEqual(got["both_bits"]["00"]["ranges"]["C"], [["2","2"]])
        self.assertEqual(got["both_bits"]["10"]["ranges"]["C"], [["0","1"]])
        self.assertEqual(got["two_bits_can_fix_other_orders"], ["C"])

    def test_prior_view_both_answers_reveal_everything(self):
        # An observer who already knows A's share can learn the whole table
        # from either branch, even when aggregate ranges look unchanged.
        q = tools.with_reports(case(), tools.report("A", 1, PIN))
        got = run(q)
        self.assertEqual(got["before"]["column_vectors"], "2")
        self.assertEqual(got["before"]["already_fixed"], ["A"])
        for name in ("yes", "no"):
            self.assertTrue(got["joint"][name]["entire_column_fixed"])
            self.assertEqual(got["joint"][name]["newly_fixed"], ["B","C"])
        self.assertEqual(got["joint"]["no"]["ranges"]["C"], [["1","1"]])

    def test_stop_when_settled(self):
        q = tools.with_reports(case(), tools.report("A", False, PIN))
        result = run(q)
        self.assertEqual(result["decision"], "cannot_share")
        self.assertEqual(result["next_step"], "no_answer_needed")
        self.assertFalse(result["joint_can_fix_column"])
        self.assertFalse(result["joint"]["yes"]["feasible"])
        self.assertEqual(result["joint"]["no"], result["before"])
        self.assertEqual(result["both_bits"]["00"]["newly_fixed"], ["B","C"])

    def test_gap_and_counts_are_exact(self):
        q = case()
        q["question"].update(orders={"A":"2","B":"2"}, transfers={"X":"2","Y":"2"})
        no = run(q)["joint"]["no"]
        self.assertEqual(no["ranges"]["A"], [["0","0"], ["2","2"]])
        self.assertEqual(no["narrowed_but_open"], ["A","B"])
        self.assertEqual(no["column_vectors"], "2")

    def test_large_batches_preserve_ranges_on_count_cap(self):
        q = case()
        n = 10**76
        q["question"].update(orders={k:str(n) for k in "ABC"},
                             transfers={"X":str(2*n),"Y":str(n)})
        result = run(q)
        self.assertIsNone(result["before"]["column_vectors"])
        self.assertEqual(result["before"]["ranges"]["C"], [["0",str(n)]])
        self.assertEqual(result["joint"]["yes"]["ranges"]["C"], [["0",str(n-2)]])
        self.assertEqual(result["joint"]["no"]["column_vectors"], str(2*n+1))
        self.assertEqual(result["joint"]["yes"]["other_orders_narrowed_but_open"], ["C"])
        q["question"].update(orders={"A"+str(i):str(n) for i in range(128)},
                             transfers={"X":str(127*n),"Y":str(n)}, pair=["A2","A1"])
        self.assertEqual(run(q)["decision"], "rejected")  # X exceeds the 78-digit limit.
        n //= 100
        q["question"].update(orders={"A"+str(i):str(n) for i in range(128)},
                             transfers={"X":str(127*n),"Y":str(n)})
        big = run(q)
        self.assertIsNone(big["before"]["column_vectors"])
        self.assertEqual(len(big["joint"]["yes"]["ranges"]), 128)

    def test_strict_inputs_and_cli(self):
        original = case()
        over = copy.deepcopy(original)
        over.update(other="do not echo")
        bad = [b"", b"0", b'{"reports":[],"reports":[]}', b"\xff", b"x" * (c.LIMIT+1),
               json.dumps(over).encode(), json.dumps(tools.with_reports(
                   case(), tools.report("C", 3, PIN))).encode()]
        for raw in bad:
            value = c.evaluate(raw, disclosure=True)
            self.assertEqual(value["decision"], "rejected")
            self.assertIs(value["disclosure_authorized"], False)
            self.assertNotIn("do not echo", str(value))
            self.assertNotIn("joint", value)
        for args, code in [(["--preview"], 0), (["--preveiw"], 2), ([], 0)]:
            proc = subprocess.run([sys.executable,"-IB",str(HERE/"check.py"),*args],
                                  input=json.dumps(original).encode(),capture_output=True,timeout=10)
            self.assertEqual(proc.returncode, code)
            self.assertEqual(proc.stderr, b"")
            answer = json.loads(proc.stdout)
            if args == ["--preview"]:
                self.assertEqual(answer, run(original))
            if not args:
                self.assertEqual(answer, c.solve(original))


if __name__ == "__main__":
    unittest.main()
