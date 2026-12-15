"""Offline controls for task identity and separate review questions."""
import hashlib
import itertools
import json
import unittest

import verdict as v

SUBJECT = hashlib.sha256(b"example result").hexdigest()


def review(kind, value="pass"):
    return dict(subject=SUBJECT, verdict=value, verdict_scope=kind)


class TestScope(unittest.TestCase):
    def test_failure_of_attribution(self):
        d = v.summarize(SUBJECT, [review("result_validity"), review("external_participation", "fail")])
        self.assertEqual(d["reported"], {"result_validity": "pass", "external_participation": "fail"})
        self.assertIs(d["proves_payment"], False)
        self.assertIs(d["authorizes_retry"], False)

    def test_absent_or_conflicting(self):
        self.assertEqual(v.summarize(SUBJECT, [])["reported"]["result_validity"], "unreviewed")
        a, b = review("result_validity"), review("result_validity", "fail")
        for pair in ([a, b, a], [b, a]):
            state = v.summarize(SUBJECT, pair)["reported"]
            self.assertEqual(state, dict(result_validity="conflict", external_participation="unreviewed"))

    def test_one_axis_at_a_time(self):
        for x, y in itertools.product(("pass", "fail"), repeat=2):
            votes = [review("result_validity", x), review("external_participation", y)]
            a = v.summarize(SUBJECT, votes)
            self.assertEqual(a["reported"], dict(result_validity=x, external_participation=y))
            self.assertEqual(a, v.summarize(SUBJECT, votes[::-1] + votes))

    def test_ambiguous_review(self):
        row = review("external_participation")
        for bad in (dict(subject=SUBJECT, verdict="fail"), dict(row, subject="a"*64),
                    dict(row, verdict=1), dict(row, disposition="fail"), review("payment"),
                    dict(row, verdict_scope=None)):
            with self.assertRaises(ValueError):
                v.summarize(SUBJECT, [bad])

    def test_published_cases(self):
        for tid, (n, distance, count) in v.SPECS.items():
            r, raw = v.example(tid)
            d = json.loads(raw)
            self.assertEqual(raw, v.encode(d))
            self.assertEqual(tid, d["task_id"])
            self.assertEqual(sorted(set(d["words"])), d["words"])
            self.assertEqual(len(d["words"]), count)
            self.assertTrue(all(len(x) == n and set(x) <= set("01") for x in d["words"]))
            self.assertEqual(hashlib.sha256(raw).hexdigest(), r["result_sha256"])
            self.assertEqual(distance, r["minimum_distance"])
            self.assertEqual(r["external_participation"], "unverified")
            self.assertIs(r["submitted"], False)

    def test_repeated_and_nearby_words(self):
        cases = json.loads(v.HERE.read_bytes())
        for tid in v.SPECS:
            values = v.integers(tid, cases)
            for change in (0, 3):
                values[1] = values[0] ^ change
                with self.assertRaisesRegex(ValueError, "overlapping"):
                    v.minimum(tid, values)

    def test_parity_is_required_for_puncturing(self):
        values = v.hamming16()
        values[0] ^= 1
        with self.assertRaisesRegex(ValueError, "parity"):
            v.minimum("ecc-16-d4", values)

    def test_code_cannot_be_relabelled(self):
        doc = json.loads(v.example("ecc-17-d3")[1])
        prior = hashlib.sha256(v.encode(doc)).digest()
        doc["task_id"] = "ecc-24-d6"
        self.assertNotEqual(prior, hashlib.sha256(v.encode(doc)).digest())


if __name__ == "__main__":
    unittest.main()
