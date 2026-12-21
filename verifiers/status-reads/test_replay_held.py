"""Independent checks against explicitly constructed generation-eight inputs."""
from hashlib import sha256
import importlib.util
from itertools import combinations, permutations, product
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch
from cryptography.exceptions import InvalidSignature

PATH = Path(__file__).with_name("replay_held.py")
spec = importlib.util.spec_from_file_location("fixture_reader", PATH)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
SESSION, CURRENT, RECORD = m.read_fixture()


def tag(text):
    return sha256(text.encode("ascii")).hexdigest()


def build(ids, bits):
    return dict(basis=tag("base contract"), generation=8, deferred=[
        dict(id=tag(f"op {i}"), revision=tag(f"alternative {i}" if flag else f"terms {i}"))
        for i, flag in zip(ids, bits)
    ])


class Replay(unittest.TestCase):
    def test_independent_readers(self):
        def run():
            return subprocess.check_output([sys.executable, "-IB", str(PATH)], timeout=20)
        first = run()
        self.assertEqual(first, run())
        self.assertEqual(first, m.wire(m.replay(SESSION, CURRENT, RECORD)) + b"\n")
        result = json.loads(first)
        self.assertIs(result["reproduced"], True)
        self.assertEqual(result["coverage"], "unknown")
        self.assertEqual(result["authorized_actions"], [])
        self.assertEqual(result["decision"], "hold")
        self.assertEqual(result["reason"], "different_local_revision")

    def test_identity(self):
        self.assertEqual(CURRENT, m.wire(build((1, 2, 3), (0, 0, 1))))
        original = m.restore(SESSION)["original"]
        self.assertEqual(original, build((1, 2, 3), (0, 0, 0)))
        self.assertEqual(m.digest(CURRENT), "9a4a2df27d95a68e27d99154784aac7754c26fdf9ac89a20438bbffd9441f93e")
        self.assertNotEqual(m.billing_revision(**original), m.billing_revision(**json.loads(CURRENT)))

    def test_six_orders_one_revision_one_exact_record(self):
        case = m.restore(SESSION)
        alt = json.loads(CURRENT)
        raw, revisions, replays = set(), set(), 0
        for order in permutations(alt["deferred"]):
            variant = dict(alt, deferred=list(order))
            message = m.wire(variant)
            raw.add(m.digest(message))
            revisions.add(m.billing_revision(**variant))
            result = m.observe(case, variant)
            self.assertEqual(result, dict(coverage="unknown", authorized_actions=[],
                                          decision="hold", reason="different_local_revision"))
            if message == CURRENT:
                self.assertTrue(m.replay(SESSION, message, RECORD)["reproduced"])
                replays += 1
            else:
                with self.assertRaises(ValueError):
                    m.replay(SESSION, message, RECORD)
        self.assertEqual((len(raw), len(revisions), replays), (6, 1, 1))

    def test_all_equal_generation_alternatives(self):
        case = m.restore(SESSION)
        holds, matches = 0, 0
        for items in combinations(range(1, 5), 3):
            for flags in product((False, True), repeat=3):
                alt = build(items, flags)
                for order in permutations(alt["deferred"]):
                    result = m.observe(case, dict(alt, deferred=list(order)))
                    self.assertEqual(result["coverage"], "unknown")
                    self.assertEqual(result["authorized_actions"], [])
                    if items == (1, 2, 3) and not any(flags):
                        self.assertEqual(result["decision"], "matches_fixture")
                        matches += 1
                    else:
                        self.assertEqual((result["decision"], result["reason"]),
                                         ("hold", "different_local_revision"))
                        holds += 1
        self.assertEqual((holds, matches), (186, 6))
        self.assertEqual(m.observe(case, None), dict(decision="hold", reason="missing_inventory",
                                                   coverage="unknown", authorized_actions=[]))

    def test_different_input_or_result_is_not_original(self):
        original = m.wire(m.restore(SESSION)["original"])
        for before, supplied, review in (
                (SESSION + b" ", CURRENT, RECORD), (SESSION, CURRENT + b"\n", RECORD),
                (SESSION, original, RECORD), (SESSION, b"", RECORD),
                (SESSION, CURRENT, RECORD.replace(b"unknown", b"known")),
                (SESSION, CURRENT, RECORD.replace(b"hold", b"match"))):
            with self.assertRaises(ValueError):
                m.replay(before, supplied, review)

    def test_review_must_be_signed(self):
        changed = RECORD.replace(b'"unknown"', b'"known"')
        self.assertNotEqual(changed, RECORD)
        with patch.object(m, "RECORD", m.digest(changed)), self.assertRaises(InvalidSignature):
            m.replay(SESSION, CURRENT, changed)

    def test_failed_verification_is_never_reproduction(self):
        # Simulate a local file failing validation.
        with patch.object(m, "read_fixture", return_value=(SESSION, b"[]", RECORD)), \
             patch.object(m.sys, "argv", [str(PATH)]), patch("builtins.print") as output:
            self.assertEqual(m.main(), 1)
            self.assertEqual(json.loads(output.call_args.args[0]),
                             dict(reproduced=False, decision="hold", reason="unverified_comparison",
                                  coverage="unknown", authorized_actions=[]))


if __name__ == "__main__":
    unittest.main()
