"""An enumerating oracle for the arithmetic, plus protocol and process checks."""
from collections import defaultdict
from itertools import combinations, product
from pathlib import Path
import importlib.util
import json
import subprocess
import sys
import unittest

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("shared_source", HERE / "check.py")
c = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(c)
PIN = "7bdaab98b7976a544c5477a1fd8e98b14d3cc2b70f1be5e96166f180c6a14374"


def example(name="example"):
    return json.loads((HERE / (name + ".json")).read_bytes())


def ask(rows, cols):
    q = example()
    q["question"]["orders"] = dict(zip("ABC", map(str, rows)))
    q["question"]["transfers"] = dict(zip("XYZ", map(str, cols)))
    return q


def report(k, value, pin=PIN):
    field = {"positive": value} if type(value) is bool else {"units": str(value)}
    return dict(order=k, question_sha256=pin, **field)


def with_reports(q, *facts):
    return dict(q, reports=q["reports"] + list(facts))


def oracle(vectors):
    answers = {a > 0 and b > 0 for a, b, *_ in vectors}
    if answers == {True, False}:
        return "unresolved"
    if answers == {True}:
        return "forced_shared"
    if answers == {False}:
        return "cannot_share"
    raise AssertionError("missing witnesses")


def tables(total):
    # Enumerate nine independent positions whose sum is total. Do not use
    # the production bounds or its construction of the remaining columns.
    for bars in combinations(range(total + 8), 8):
        cuts = (-1,) + bars + (total + 8,)
        values = tuple(b - a - 1 for a, b in zip(cuts, cuts[1:]))
        rows = tuple(sum(values[i:i+3]) for i in (0, 3, 6))
        columns = tuple(sum(values[i::3]) for i in range(3))
        yield (rows, columns), values[1::3]


class SharedSource(unittest.TestCase):
    def compare(self, q, vectors):
        got = c.solve(q)
        self.assertEqual(got["decision"], oracle(vectors))
        probes = []
        for i, key in enumerate("AB"):
            cells = sorted({v[i] for v in vectors})
            self.assertEqual(got["feasible"][key], [str(cells[0]), str(cells[-1])])
            if got["decision"] == c.OPEN and cells[0] == 0:
                probes.append(key)
            if got["decision"] != c.OPEN or len(cells) == 1:
                self.assertNotIn(key, got["if_exact"])
                continue
            seen = []
            for run in got["if_exact"][key]:
                self.assertLessEqual(int(run["from"]), int(run["through"]))
                for n in range(int(run["from"]), int(run["through"]) + 1):
                    seen.append(n)
                    group = [v for v in vectors if v[i] == n]
                    self.assertEqual(run["decision"], oracle(group))
                    if run["decision"] == c.OPEN:
                        self.assertEqual(run["ask_positive"], "BA"[i])
                        for v in group:
                            self.assertEqual(v[1-i] > 0, v[0] > 0 and v[1] > 0)
                    else:
                        self.assertNotIn("ask_positive", run)
            self.assertEqual(seen, cells)
        self.assertEqual(got["positive_probes"], probes)
        self.assertEqual(got["max_positive_probes"], len(probes))
        for v in vectors:
            if got["decision"] == c.OPEN:
                self.assertEqual(all(v["AB".index(name)] > 0 for name in probes),
                                 v[0] > 0 and v[1] > 0)
        return got

    def test_small_complete_tables_and_disclosures(self):
        groups = defaultdict(set)
        count = 0
        for total in range(7):
            for key, col in tables(total):
                groups[key].add(col)
                count += 1
        self.assertEqual(count, 5005)
        self.assertEqual(len(groups), 1596)
        cases = 0
        for (rows, cols), vectors in groups.items():
            q = ask(rows, cols)
            pin = self.compare(q, vectors)["question_sha256"]
            cases += 1
            for i, name in enumerate("ABC"):
                for val in {v[i] for v in vectors}:
                    self.compare(with_reports(q, report(name, val, pin)),
                                 [v for v in vectors if v[i] == val])
                    cases += 1
                for val in (True, False):
                    sub = [v for v in vectors if (v[i] > 0) == val]
                    q2 = with_reports(q, report(name, val, pin))
                    if sub:
                        self.compare(q2, sub)
                    else:
                        self.rejected(q2, "inconsistent_reports")
                    cases += 1
        print(f"{count} tables, {len(groups)} margin pairs, {cases} checks")

    def test_multiple_reports_against_reachable_sums(self):
        # A different method for larger batches. Build the reachable totals of
        # the other orders by repeatedly adding their sets of discrete amounts.
        from random import Random
        random = Random(3471)
        states = set()
        for _ in range(2500):
            size = random.randint(2, 9)
            rows = {k: random.randint(0, 10) for k in "ABCDEFGHI"[:size]}
            total = sum(rows.values())
            source = random.randint(0, total)
            rest = total - source
            left = random.randint(0, rest)
            q = example()
            q["question"].update(orders={k: str(n) for k, n in rows.items()},
                                 transfers={"X": str(left), "Y": str(source),
                                            "Z": str(rest - left)})
            pin = c.solve(q)["question_sha256"]
            allowed = {}
            for k, n in rows.items():
                values = set(range(n + 1))
                choice = random.randrange(5)
                if choice == 0:
                    v = random.randint(0, n)
                    values = {v}
                    q["reports"].append(report(k, v, pin))
                elif choice in (1, 2):
                    flag = choice == 1
                    values = {v for v in values if (v > 0) == flag}
                    q["reports"].append(report(k, flag, pin))
                allowed[k] = values
            reachable = {0}
            for k in list(rows)[2:]:
                reachable = {i+j for i in reachable for j in allowed[k]}
            vectors = [(a, b) for a in allowed["A"] for b in allowed["B"]
                       if source-a-b in reachable]
            if vectors:
                states.add(self.compare(q, vectors)["decision"])
            else:
                self.rejected(q, "inconsistent_reports")
                states.add("rejected")
        self.assertEqual(states, {"rejected", c.YES, c.NO, c.OPEN})

    def test_full_field_example(self):
        def splits(n):
            return [(i, j, n-i-j) for i in range(n+1) for j in range(n+1-i)]
        # Enumerate by order. Distinct full tables can share one Y vector.
        vectors = [tuple(row[1] for row in r)
                   for r in product(splits(5), splits(6), splits(4))
                   if tuple(map(sum, zip(*r))) == (4, 6, 5)]
        self.assertEqual(len(vectors), 195)
        self.assertEqual(sum(a > 0 and b > 0 for a, b, _ in vectors), 140)
        self.assertEqual(self.compare(example(), vectors)["question_sha256"], PIN)
        for i, key in enumerate("AB"):
            resolved = 0
            for n in sorted({v[i] for v in vectors}):
                selected = [v for v in vectors if v[i] == n]
                q = with_reports(example(), report(key, n))
                got = self.compare(q, selected)
                if got["decision"] != c.OPEN:
                    resolved += len(selected)
                for b in (True, False):
                    rest = [v for v in selected if (v[1-i] > 0) == b]
                    q2 = with_reports(q, report("BA"[i], b))
                    if rest:
                        self.compare(q2, rest)
                    else:
                        self.rejected(q2, "inconsistent_reports")
            self.assertEqual(resolved, [80, 60][i])

    def test_individual_ranges_can_mislead(self):
        q = ask([1, 1], [1, 1])
        self.compare(q, [(1, 0), (0, 1)])
        r = c.solve(q)
        self.assertEqual(r["decision"], c.NO)
        self.assertEqual(r["feasible"], {"A": ["0", "1"], "B": ["0", "1"]})

    def test_names_order_and_axis(self):
        q = example()
        q["question"]["pair"].reverse()
        q["question"]["orders"] = {"C": "4", "B": "6", "A": "5"}
        self.assertEqual(c.solve(q), c.solve(example()))
        q["question"]["pair"] = ["C", "B"]
        q["question"]["source"] = "X"
        self.assertNotEqual(c.solve(q)["question_sha256"], PIN)
        self.assertEqual(c.solve(q)["feasible"], {"B": ["0", "4"], "C": ["0", "4"]})
        self.rejected(with_reports(q, report("A", 0)), "different_question")

    def test_multiple_reports(self):
        q = example()
        items = [report("C", 4), report("B", True), report("A", True)]
        result = c.solve(with_reports(q, *items))
        self.assertEqual(result["decision"], c.YES)
        self.assertEqual(result["feasible"], {"A": ["1", "1"], "B": ["1", "1"]})
        self.assertEqual(c.solve(with_reports(q, *items[::-1], items[2])), result)
        self.rejected(with_reports(q, *items, report("C", 3)), "inconsistent_reports")
        self.rejected(with_reports(q, report("B", 3), report("A", 4)), "inconsistent_reports")
        self.rejected(with_reports(q, report("B", False), report("A", False)), "inconsistent_reports")

    def test_one_transfer_and_large_amounts(self):
        n = 10 ** 77
        self.assertEqual(c.solve(ask([n, 2*n], [0, 3*n]))["decision"], c.YES)
        q = ask([1, n+1], [n, 2])
        q["question"].update(source="X")
        self.assertEqual(c.solve(q)["positive_probes"], ["A"])
        q = ask([0, 0], [0, 0])
        q["question"]["transfers"] = {"Y": "0"}
        self.assertEqual(c.solve(q)["decision"], c.NO)
        q = example()
        q["question"].update(orders={f"R{i}": str(n) for i in range(128)},
                             transfers={f"T{i}": str(n) for i in range(128)},
                             pair=["R4", "R5"], source="T3")
        self.assertEqual(c.solve(q)["decision"], c.OPEN)

    def test_replay_binding(self):
        for patch in ({"batch_sha256": "a"*64}, {"source": "Z"},
                      {"orders": {"A": "6", "B": "5", "C": "4"}},
                      {"transfers": {"X": "3", "Y": "6", "Z": "6"}},
                      {"pair": ["A", "C"]}):
            q = example("after-two")
            q["question"].update(patch)
            self.rejected(q, "different_question")

    def rejected(self, doc, reason="invalid_input"):
        data = doc if isinstance(doc, bytes) else json.dumps(doc).encode()
        answer = c.evaluate(data)
        self.assertEqual(answer, dict(c.FLAGS, protocol=c.PROTOCOL, decision="rejected", reason=reason))

    def test_malformed(self):
        for raw in (b"", b"[]", b"\xff", b'{"u":1,"u":2}', b"{}" + b" " * c.LIMIT,
                    b"[" * 4000, b"1e3", b"true", b"NaN", b"{}{}"):
            self.rejected(raw)
        raw = json.dumps(example()).replace('"A": "5"', '"A":"9","A":"5"')
        self.rejected(raw.encode())
        for n in (0, 1.0, True, None, {}, "", "+5", "5 ", "5\n", "05", "-1", "2.0", "1"*79, "５"):
            q = example()
            q["question"]["orders"]["A"] = n
            self.rejected(q)
        for patch in ({"pair": ["A", "A"]}, {"pair": ["A", []]}, {"pair": []},
                      {"source": "I"}, {"batch_sha256": "C"*64}, {"model": "earliest"},
                      {"memo": "private"}, {"orders": {"A": "15"}}, {"forbidden": []},
                      {"transfers": {}}, {"orders": {"a": "10", "B": "5"}}):
            q = example()
            q["question"].update(patch)
            self.rejected(q)
        self.rejected(ask([2, 4, 0], [0, 4]), "unbalanced_totals")
        self.rejected(with_reports(example(), *([report("A", 1)]*513)))
        for item in (dict(report("A", 1), positive=True), {"order": "A", "units": "1"},
                     report("D", 2), dict(report("A", True), positive="YES")):
            self.rejected(with_reports(example(), item))

    def test_cli(self):
        for name, state in (("example", c.OPEN), ("after-two", c.OPEN),
                            ("confirmed", c.YES), (None, "rejected")):
            raw = (HERE / (name + ".json")).read_bytes() if name else b'{"secret":"never echo"}'
            run = subprocess.run([sys.executable, "-IB", str(HERE / "check.py")],
                                 input=raw, capture_output=True, timeout=10)
            self.assertEqual(run.returncode, 0 if name else 2)
            self.assertEqual(run.stderr, b"")
            self.assertNotIn(b"never echo", run.stdout)
            doc = json.loads(run.stdout)
            self.assertEqual(doc["decision"], state)
            self.assertIs(doc["payment_authorized"], False)
            self.assertIs(doc["retry_authorized"], False)
            self.assertEqual(doc["action"], "hold")
            if name == "after-two":
                self.assertEqual(doc["positive_probes"], ["B"])


if __name__ == "__main__":
    unittest.main()
