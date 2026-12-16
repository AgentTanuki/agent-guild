"""Every test uses synthetic aliases. No signer, service, wall clock or network."""
from copy import deepcopy
from itertools import combinations, permutations, product
import json
import subprocess
import sys
from unittest import TestCase

from example import card, run, windows


def brute(choices, limit):
    values = [sum(x <= limit for x in positions) for positions in product(*choices)
              if len(set(positions)) == len(positions)]
    return (min(values), max(values)) if values else None


class Review(TestCase):
    def evaluate(self, data, reason="conditional_count"):
        original = deepcopy(data)
        result = windows.review(data)
        self.assertEqual(original, data)
        self.assertEqual(result["reason"], reason)
        self.assertEqual(result["authorized_actions"], [])
        self.assertEqual(result["decision"], "hold")
        for k in ("assignment_proven", "payment_proven", "evidence_verified"):
            self.assertIs(result[k], False)
        if reason != "conditional_count":
            self.assertNotIn("lower", result)
            self.assertEqual(result["threshold"], "unresolved")
        return result

    def test_four_way_overlap(self):
        choices = [[1,3,4], [1,3,4], [2,4], [2,4,5]]
        for order in permutations(choices):
            for cutoff in range(1,6):
                answer = self.evaluate(card(order, through=cutoff))
                self.assertEqual((answer["lower"],answer["upper"]),brute(order, cutoff))

    def test_exhaustive_small_assignments(self):
        # All nonempty subsets of three positions for each of 1, 2, 3 slots.
        choices = [p for n in range(1,4) for p in combinations((1,2,3),n)]
        trials = 0
        for length in range(1,4):
            for slots in product(choices, repeat=length):
                for bound in (1,2,3):
                    expected = brute(slots, bound)
                    actual = windows.review(card(slots, through=bound))
                    if expected is None:
                        self.assertEqual(actual["reason"], "incompatible_candidates")
                    else:
                        self.assertEqual((actual["lower"], actual["upper"]), expected)
                    trials += 1
        self.assertEqual(trials, 1197)

    def test_unassigned_is_sometimes_countable(self):
        for k,b in [(12,(0,0)), (13,(0,1)), (20,(0,1)), (21,(1,1)), (50,(1,1))]:
            a = self.evaluate(card([[13,21]], through=k))
            self.assertEqual((a["lower"],a["upper"]), b)
            self.assertEqual(a["multi_candidate_slots"], 1)

    def test_overlap_keeps_rank_one_unique(self):
        a = self.evaluate(card([[1,2],[1,2]], through=1, minimum=2))
        self.assertEqual((a["lower"],a["upper"],a["threshold"]), (1,1,"below"))
        self.evaluate(card([[11],[11]]), "incompatible_candidates")

    def test_forced_unobserved_side(self):
        # The second slot takes 1. The first two no longer have two early choices.
        a = self.evaluate(card([[1,40],[1],[5,40]], through=5))
        self.assertEqual((a["lower"],a["upper"]), (2,2))

    def test_half_open(self):
        result = run()["scheduler"]
        self.assertEqual(result["first_flag"], {"AB":"Y", "BA":"X"})
        self.assertEqual(result["winner"], "Y")
        self.assertEqual(result["adjacent"], ["00","10","10","01","01","00"])
        one = [self.evaluate(card([[1]],at=t,window=(0,1)))["lower"] for t in (0,1)]
        self.assertEqual(one,[1,0])

    def test_replay_collapses_only_equal_facts(self):
        base = card([[5,40],[1]])
        x = deepcopy(base["awards"][0])
        x["positions"].reverse()
        base["awards"].append(x)
        z = self.evaluate(base)
        self.assertEqual(z["repeated_observations"], 1)
        self.assertEqual(z["unique_awards"], 2)
        x["positions"] = [5]
        self.evaluate(base, "event_conflict")

    def test_changed_task_is_a_conflict_even_out_of_window(self):
        base = card([[8],[5]])
        base["awards"][1].update(task="second",event="e1",at=30)
        self.evaluate(base, "event_conflict")

    def test_multiple_events_one_rank(self):
        base = card([[10],[20]])
        base["awards"][1]["rank"] = 1
        self.evaluate(base, "rank_conflict")

    def test_split_timestamps(self):
        base = card([[10],[20]])
        base["awards"][1]["at"] = 20
        self.evaluate(base, "time_conflict")

    def test_rank_gap(self):
        base = card([[2],[3]])
        base["awards"][1]["rank"] = 3
        self.evaluate(base, "missing_rank")
        base["complete"] = False
        self.assertIsNone(self.evaluate(base)["upper"])

    def test_distinct_tasks_and_repeated_positions(self):
        a = card([[2]])
        for key,t in (("b",10), ("c",20), ("d",9)):
            a["awards"].append(dict(task=key, rank=1, event=key, at=t, positions=[2]))
        z = self.evaluate(a)
        self.assertEqual((z["lower"],z["upper"],z["in_window"]), (2,2,2))

    def test_partial_period(self):
        z = self.evaluate(card([[23]], through=20, complete=False))
        self.assertEqual((z["observed_upper"], z["upper"], z["threshold"]), (0,None,"unresolved"))
        z = self.evaluate(card([[13,21]], complete=False))
        self.assertEqual((z["lower"], z["upper"], z["threshold"]), (1,None,"met"))
        self.assertEqual(self.evaluate(card([],complete=False))["threshold"], "unresolved")
        self.assertEqual(self.evaluate(card([]))["threshold"], "below")

    def test_never_silently_drops_incomplete_candidates(self):
        for v in ([],None,[1]*65,"unknown"):
            d = card([[1]], at=25)
            d["awards"][0]["positions"] = v
            self.evaluate(d,"incomplete_candidates")
        self.evaluate(card([[2,2]]),"repeated_candidate")

    def test_limits(self):
        a = card([list(range(1,65))]*64,through=33)
        z = self.evaluate(a)
        self.assertEqual((z["lower"],z["upper"]), (33,33))
        self.evaluate(card([[1]]*513),"invalid_input")
        self.evaluate(card([[1]]*65),"invalid_input")
        self.evaluate(card([list(range(1,66))]),"incomplete_candidates")

    def test_no_loose_numerics(self):
        for bad in (True,False,None,2.0,"2",2**53,-1):
            for key in ("through","min_awards","version"):
                data=card([[2]])
                data[key]=bad
                self.evaluate(data, "invalid_input")
            for k in ("at","rank","positions"):
                data=card([[2]])
                data["awards"][0][k]=[bad] if k=="positions" else bad
                self.evaluate(data,"invalid_input")

    def test_exact_fields(self):
        for change in (dict(complete=1),dict(through=0),dict(min_awards=0),dict(version=2),
                       dict(window=[1,1]),dict(window=[8,2]),dict(window=[1,None]),
                       dict(secret="redact"),dict(awards=[{"rank":2}])):
            self.evaluate(card([[8]]) | change, "invalid_input")
        for key in ("event","task"):
            for s in ("", "A", "5", "a/b", "a\n", "a"*32, None, 4):
                data=card([[1]])
                data["awards"][0][key]=s
                self.evaluate(data,"invalid_input")

    def test_bytes_and_duplicate_keys(self):
        valid=json.dumps(card([[1]])).encode()
        self.assertEqual(windows.read(valid),windows.review(card([[1]])))
        for blob in (b"",b"{",b"\xff",b"["*1200,valid+b" "*131072,valid.decode(),
                     valid.replace(b'"at":',b'"at":19,"at":'),b'{"version":1,'+valid[1:],
                     valid.replace(b'"at": 19',b'"at": NaN')):
            out=windows.read(blob)
            self.assertEqual(out["threshold"],"unresolved")
            self.assertEqual(out["authorized_actions"],[])

    def test_cli(self):
        for payload, expected in ((json.dumps(card([[13,21]])).encode(),0),(b"do_not_echo",1)):
            z=subprocess.run([sys.executable,"-B",windows.__file__],input=payload,
                             capture_output=True,timeout=10)
            self.assertEqual(z.returncode,expected)
            self.assertNotIn(b"do_not_echo",z.stdout+z.stderr)
            self.assertEqual(json.loads(z.stdout),windows.read(payload))
