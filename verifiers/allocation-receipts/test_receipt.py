"""Independent counts, forced fallbacks and byte-level replay tests."""
from collections import Counter, defaultdict
from copy import deepcopy
from hashlib import sha256
from itertools import combinations_with_replacement
import json
from pathlib import Path
from random import Random
import sys
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import receipt as R

A = R.A
T = A.T
FULL = (HERE / "example.json").read_bytes()
ANSWER = json.loads(FULL)
ORIGINAL = {k: v for k, v in ANSWER.items() if k not in ("request_sha256", "answers")}


def only(**overrides):
    return R.run(R.encode({**ORIGINAL, **overrides}))


def exhaustive():
    # Build complete labelled nonnegative tables directly by placing tokens.
    # Group by both margins, then test the fast path and forced cutoff.
    rng = Random(1218)
    cases = trials = bounded = 0
    for width, height, units, drop in ((2, 3, 7, ()), (3, 3, 5, ()),
                                        (3, 3, 7, (0, 4)), (3, 3, 6, (1, 3, 4, 5, 7)),
                                        (4, 3, 5, (1, 2, 6, 9)), (4, 4, 6, (0, 3, 5, 7, 8, 10, 13, 14))):
        nodes = [("job", i, 1) for i in range(height)] + [("event", i, 0) for i in range(width)]
        edges = [(e, j) for e in nodes[height:] for j in nodes[:height]]
        edges = [pair for i, pair in enumerate(edges) if i not in drop]
        groups = defaultdict(list)
        for placements in combinations_with_replacement(range(len(edges)), units):
            counts = Counter(placements)
            table = tuple(counts[k] for k in range(len(edges)))
            margins = Counter(v for i in placements for v in edges[i])
            groups[tuple(margins[v] for v in nodes)].append(table)
        for key, tables in groups.items():
            target = rng.choice(nodes[:height])
            early = {q for q in nodes[height:] if rng.randrange(2)}
            bound = rng.randint(0, key[nodes.index(target)] + 1)
            floor = rng.randrange(2)
            all_entries = dict.fromkeys(edges, floor)
            totals = dict(zip(nodes, key))
            for left, right in edges:
                totals[left] += floor
                totals[right] += floor
            fixed = {}
            if rng.randrange(3) == 1:
                pos = rng.randrange(len(edges))
                fixed[edges[pos]] = tables[0][pos] + floor
                tables = [t for t in tables if t[pos] == tables[0][pos]]
            expected = sum(sum(n + floor for (e, j), n in zip(edges, v)
                               if e in early and j == target) >= bound for v in tables)
            args = (totals, all_entries, fixed, target, early, bound)
            for work in (0, A.WORK):
                lo, hi, yes, _ = A._bounds(*args, work=work)
                if not (0 < lo <= len(tables) <= hi and
                        (yes is None or yes == expected) and
                        (work == 0 or (lo == hi and yes == expected))):
                    raise AssertionError((work, args, lo, hi, yes, len(tables), expected))
                trials += 1
                bounded += int(lo != hi)
            cases += 1
    return cases, trials, bounded


class Statements(unittest.TestCase):
    def test_example(self):
        x = R.run(FULL)
        self.assertEqual(x["review"]["after"], ["6", "6"])
        self.assertEqual((x["predicate"], x["remaining"]["exact"], x["remaining"]["meeting"]),
                         ("always", "5", "5"))
        self.assertEqual(x["record_sha256"], "fa4541828a266ac51d10ce14b98937edf5c411813bcab48140270ac3db63aced")

    def test_original(self):
        d = only()
        self.assertEqual(d["predicate"], "undetermined")
        r = d["remaining"]
        self.assertEqual((r["exact"], r["meeting"], r["below"]), ("23", "12", "11"))
        self.assertEqual(d["review"]["request_sha256"], ANSWER["request_sha256"])

    def test_same_uncertainty_and_different_decisions(self):
        # A single disclosed integer amount can leave several plausible paid splits.
        for z, n in enumerate((5, 6, 5, 4, 3)):
            d = only(request_sha256=ANSWER["request_sha256"], answers=[[13, 1, 8, 1, str(z)]])
            self.assertEqual(d["predicate"], "always" if z >= 2 else "never")
            self.assertEqual(d["remaining"]["exact"], str(n))
            self.assertEqual(d["remaining"]["meeting"], str(n if z >= 2 else 0))

    def test_hold(self):
        for x in (R.run(FULL), only(), only(offers=[]), only(offers=None),
                  only(fee_cap="0"), only(known=[]), only(threshold=False)):
            self.assertEqual(x["authorized_actions"], [])
            self.assertEqual(x["decision"], "hold")
            self.assertFalse(x["source_verified"] or x["transfer_verified"])
            self.assertIsNone(x["bookable_units"])

    def test_unknown_and_over_cap(self):
        for d in (only(fee_cap="0"), only(offers=[])):
            self.assertEqual(d["remaining"]["exact"], "23")
            self.assertEqual(d["predicate"], "undetermined")
        self.assertEqual(only(offers=[], answers=[])["reason"], "unused_answer")

    def test_scope(self):
        for change in (dict(threshold="5"), dict(context_sha256="2"*64), dict(target=[8, 1]),
                       dict(known=[[13, 1, 8, 1, "2"]]), dict(eligible=[[12, 0]])):
            self.assertEqual(only(**change)["reason"], "question_mismatch")

    def test_coverage(self):
        for changed in ([], [[13, 1, 8, 1, "5"]], [[12, 0, 8, 1, "2"]],
                        [[13, 1, 8, 1, "2"]]*2, [[13, 1, 8, 1, "02"]]):
            d = only(request_sha256=ANSWER["request_sha256"], answers=changed)
            self.assertNotIn("remaining", d)
        self.assertNotIn("remaining", only(answers=ANSWER["answers"], request_sha256="3"*64))

    def test_receipt_line(self):
        out = R.run(FULL)
        body = R.encode(out) + b"\n"
        self.assertTrue(R.same_record(FULL, body))
        self.assertFalse(R.same_record(FULL, body.strip()))
        self.assertFalse(R.same_record(FULL + b" ", body))
        self.assertFalse(R.same_record(b"{}", body))
        altered = deepcopy(out)
        altered["remaining"]["exact"] = "1"
        del altered["record_sha256"]
        altered["record_sha256"] = sha256(R.encode(altered)).hexdigest()
        self.assertFalse(R.same_record(FULL, R.encode(altered) + b"\n"))
        other = R.encode({**ANSWER, "answers": [[13, 1, 8, 1, "1"]]})
        self.assertEqual(R.run(other)["predicate"], "never")
        self.assertFalse(R.same_record(other, body))

    def test_bad_input(self):
        for raw in (None, FULL*2000, b'"q"', b"[]", FULL + FULL, b"\xff", b"\0", b"{" + b"["*1200,
                    b"[" * 1300 + b"]" * 1300, FULL.replace(b'"mode"', b'"unknown"'),
                    FULL.replace(b'"mode"', b'"mode":"review","mode"'),
                    R.encode({**ANSWER, "index": True}), R.encode({**ANSWER, "plan": []}),
                    R.encode({**ANSWER, "mode": "question"}), R.encode({**ANSWER, "fee_cap": None})):
            x = R.run(raw)
            self.assertEqual(x["reason"], "invalid_request")
            self.assertNotIn("record_sha256", x)

    def test_nonuniform_large_cycle(self):
        h = 10**25
        plan = T.A.PLAN + f"\n1,1,1,1,{h}\n1,2,1,1,{h}\n".encode()
        events = T.A.EVENTS + f"\n1,1,0,1,{h+2}\n1,2,0,1,{h-2}\n".encode()
        for start in (1, 2):
            ask = dict(target=[1, 1], eligible=[[start, 0]], threshold="6", context_sha256="a"*64)
            d = A.explain(plan, events, **ask, question_sha256=T.question(plan, events, **ask),
                          offers=[], fee_cap="0")
            self.assertEqual(d["remaining"]["exact"], str(h-1))
            self.assertEqual(d["remaining"]["below"], str(4 if start == 1 else 6))

    def test_long_upper_bound(self):
        p = T.A.PLAN+b"\n"+b"".join(f"1,{n},1,1,{4*10**28}\n".encode() for n in range(1, 13))
        e = T.A.EVENTS+b"\n"+b"".join(f"1,{n},0,1,{3*10**28}\n".encode() for n in range(1, 17))
        args = dict(target=[1, 1], eligible=[[1, 0]], threshold="1", context_sha256="b"*64)
        d = A.explain(p, e, **args, question_sha256=T.question(p, e, **args), offers=[], fee_cap="0")
        self.assertEqual(d["predicate"], "undetermined")
        self.assertIsNone(d["remaining"]["exact"])
        self.assertIsNone(d["remaining"]["meeting"])
        self.assertGreater(len(d["remaining"]["maximum"]), 4300)
        self.assertGreater(len(d["remaining"]["minimum"]), 900)
        self.assertEqual(A._decimal(10 ** 4550 + 10 ** 300 + 5),
                         "1"+"0"*4249+"1"+"0"*299+"5")

    def test_parallel_components(self):
        a, b = ("event", 1, 0), ("event", 2, 0)
        c, d = ("event", 3, 0), ("event", 4, 0)
        i, j = ("job", 1, 1), ("job", 2, 1)
        k, l = ("job", 3, 1), ("job", 4, 1)
        links = [(a, i), (a, j), (b, i), (b, j), (c, k), (d, k), (c, l), (d, l)]
        counts = dict.fromkeys([a, b, c, d, i, j, k, l], 10)
        self.assertEqual(A._bounds(counts, dict.fromkeys(links, 1), {}, i, {a}, 4, 0)[:3],
                         (81, 81, 54))


    def test_two_cycles_share_one_job(self):
        # Ignoring this common vertex would double count the amount it is owed.
        x, y, z, w = [("event", n, 0) for n in range(4)]
        a, b, c = [("job", i, 1) for i in range(3)]
        links = [(x, a), (x, b), (y, a), (y, b), (z, a), (z, c), (w, a), (w, c)]
        counts = dict.fromkeys([x, y, z, w, b, c], 10)
        counts[a] = 20
        vals = (counts, dict.fromkeys(links, 0), {}, a, {x, z}, 11)
        self.assertEqual(A._bounds(*vals, work=0)[:3], (121, 121, None))
        self.assertEqual(A._bounds(*vals)[:3], (121, 121, 55))

    def test_known_table(self):
        d = deepcopy(ORIGINAL)
        src = d["plan"].encode("ascii")
        events = d["events"].encode("ascii")
        args = {k: d[k] for k in ("context_sha256", "target", "eligible", "threshold")}
        args["known"] = [[13, 1, 8, 1, "0"]]
        a = only(known=args["known"], question_sha256=T.question(src, events, **args))
        self.assertEqual(a["predicate"], "never")
        self.assertEqual(a["remaining"]["exact"], "5")
        self.assertEqual(a["evidence_stage"], "original")
        b = only(events=d["events"]+d["events"].splitlines()[1]+"\n")
        self.assertEqual(b["review"]["repeated_events"], 1)
        self.assertEqual(b["remaining"]["exact"], "23")
        self.assertNotEqual(only()["input_sha256"], b["input_sha256"])

    def test_index(self):
        src = ORIGINAL["plan"].encode("ascii")
        events = ORIGINAL["events"].encode("ascii")
        values = [(11, 0, 7, 3), (11, 0, 8, 2), (12, 0, 7, 3),
                  (12, 0, 8, 2), (13, 1, 7, 2), (13, 1, 8, 2)]
        amount = T.A.SPLITS + b"\n" + b"".join(
            f"1,{r},{pos},{job},1,{v}\n".encode() for r, pos, job, v in values)
        args = {k: ORIGINAL[k] for k in ("context_sha256", "target", "eligible", "threshold")}
        idx = T.Q.seal(src, events, amount, ORIGINAL["context_sha256"])["index"]
        args["index"] = idx
        request = only(index=idx.decode("ascii"), question_sha256=T.question(src, events, **args))
        xs = [a + b for a in range(1, 5) for b in range(1, 5) if 1 <= 8-a-b <= 3]
        self.assertEqual(int(request["remaining"]["exact"]), len(xs))
        self.assertEqual(int(request["remaining"]["meeting"]), sum(v >= 6 for v in xs))
        self.assertNotIn("remaining", only(index=idx.decode("ascii")))
        args["known"] = [[13, 1, 8, 1, "2"]]
        local = only(known=args["known"], index=idx.decode("ascii"),
                     question_sha256=T.question(src, events, **args))
        self.assertEqual(local["remaining"]["exact"], "3")

    def test_machine_card(self):
        card = json.loads((HERE / "service.json").read_bytes())
        self.assertTrue(all((HERE.parents[1] / f).is_file() for f in card["files"]))
        data = card["example"]
        match = R.run(FULL)
        self.assertEqual(data["next_input_sha256"], match["input_sha256"])
        self.assertEqual(data["next_record_sha256"], match["record_sha256"])
        self.assertEqual(card["name"], match["version"])
        self.assertEqual(card["limits"]["enumeration_work"], A.WORK)

    def test_exhaustive(self):
        cases, trials, bounded = exhaustive()
        self.assertEqual(trials, cases * 2)
        self.assertGreater(cases, 1000)
        self.assertGreater(bounded, 50)


if __name__ == "__main__":
    unittest.main()
