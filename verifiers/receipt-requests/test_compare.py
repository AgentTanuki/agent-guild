"""Run with python -m unittest -q from this folder. All identifiers are examples."""
from copy import deepcopy
import itertools
import json
import unittest

from compare import CREATED, EXPIRES, check, content_digest, load, replay, unique
from make import make


class Cases(unittest.TestCase):
    def setUp(self):
        self.doc = load()
        self.request = self.doc["requests"]["A"]

    def result(self, label="bound", clock=CREATED):
        action = check(self.doc, label, self.request, as_of=clock)
        for k in ("authorizes_payment", "authorizes_replay", "proves_settlement", "proves_delivery"):
            self.assertIs(action[k], False)
        return action["result"]

    def test_exact_rebuild(self):
        self.assertEqual(self.doc, json.loads(make()))
        self.assertEqual(replay(self.doc)["bound"], {
            "A": "request_matches", "B": "hold_mismatch", "missing": "hold_missing_request"})
        self.assertEqual(set(replay(self.doc)["summary"].values()), {"hold_response_only"})

    def test_repeated_fields_are_ordered(self):
        a, b = [self.doc["requests"][k]["@target-uri"] for k in "AB"]
        self.assertNotEqual(a, b)
        self.assertEqual(sorted(a.split("?")[1].split("&")), sorted(b.split("?")[1].split("&")))
        self.assertEqual(self.result(), "request_matches")
        self.request = self.doc["requests"]["B"]
        self.assertEqual(self.result(), "hold_mismatch")

    def test_clock(self):
        for ts in [CREATED - 1, EXPIRES, None, True, float(CREATED)]:
            self.assertEqual(self.result(clock=ts), "hold_time")
        self.assertEqual(self.result(clock=EXPIRES - 1), "request_matches")

    def test_missing_request_and_headers(self):
        self.request = None
        self.assertEqual(self.result(), "hold_missing_request")
        self.assertEqual(self.result("summary"), "hold_response_only")
        self.request = self.doc["requests"]["A"]
        for section in [self.request, self.doc["response"], self.doc["content_digest"]]:
            for key in list(section):
                value = section.pop(key)
                self.assertEqual(self.result(), "hold_mismatch")
                section[key] = value

    def test_equal_parsed_object_is_different_content(self):
        alt = '{"ok": true}\n'
        r = self.doc["response"]
        self.assertEqual(json.loads(alt), json.loads(r["body"]))
        self.assertNotEqual(content_digest(alt), content_digest(r["body"]))
        r["body"] = alt
        self.doc["content_digest"]["response"] = content_digest(alt)
        for label in ("summary", "bound"):
            self.assertEqual(self.result(label), "hold_mismatch")

    def test_headers_must_be_unambiguous(self):
        for bad in ["A B", "abc\nxyz", "", "a\r\nb", None, 42]:
            self.request["accept"] = bad
            self.assertEqual(self.result(), "hold_mismatch")
        with self.assertRaises(ValueError):
            json.loads('{"x":0,"x":1}', object_pairs_hook=unique)

    def test_bad_pin_or_wrong_signature_scope(self):
        other = deepcopy(self.doc["proofs"]["summary"])
        self.doc["proofs"]["bound"] = other
        self.assertEqual(self.result(), "hold_mismatch")
        self.doc["public_key"] = "other"
        self.assertEqual(self.result("summary"), "hold_mismatch")

    def test_all_transcript_combinations(self):
        req = {"@method": "PUT", "@target-uri": self.doc["requests"]["B"]["@target-uri"],
               "accept": "text/plain", "accept-encoding": "gzip",
               "content-type": "text/plain", "body": '{"units":"s"}\n'}
        res = {"@status": "201", "content-type": "text/plain", "example-call-id": "demo-18",
               "example-event": "demo-chain:demo-tx:8", "body": '{"ok":false}\n'}
        original = deepcopy(self.doc)
        hits = {"summary": 0, "bound": 0}
        for flags in itertools.product([False, True], repeat=len(req) + len(res)):
            self.doc = deepcopy(original)
            self.request = self.doc["requests"]["A"]
            changed = iter(flags)
            for parent, updates in ((self.request, req), (self.doc["response"], res)):
                for key, value in updates.items():
                    if next(changed):
                        parent[key] = value
            self.doc["content_digest"] = dict(
                request=content_digest(self.request["body"]),
                response=content_digest(self.doc["response"]["body"]))
            a = self.result("summary") == "hold_response_only"
            b = self.result("bound") == "request_matches"
            hits["summary"] += a
            hits["bound"] += b
            self.assertEqual(a, not any(flags[len(req):]))
            self.assertEqual(b, not any(flags))
        self.assertEqual(hits, {"summary": 64, "bound": 1})


if __name__ == "__main__":
    unittest.main()
