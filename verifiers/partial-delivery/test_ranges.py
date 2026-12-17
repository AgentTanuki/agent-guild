"""Offline tests for retained maps, local pieces and strict single-range evidence."""
import hashlib
import itertools
import json
from pathlib import Path
import sys
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "sdk"))
from agentguild_ranges import (MAX_BYTES, MAX_MAP, MAX_PIECES, Partial, Saved, context,
                               remember, review)


def digest(v):
    return hashlib.sha256(v).hexdigest()


def encode(x):
    return json.dumps(x, sort_keys=True, separators=(",", ":")).encode("ascii")


class Ranges(unittest.TestCase):
    def setUp(self):
        self.scope = context(b"order:example:7", b"report/v1")
        self.raw = "a€bcπ\n".encode()
        self.spans = [(0, 1), (2, 5), (6, 8)]
        self.items = [Saved(self.scope, a, self.raw[a:b + 1]) for a, b in self.spans]
        self.plan, self.pin = remember(self.scope, self.raw, self.spans, mode="local")
        self.web, self.web_pin = remember(self.scope, self.raw, [(2, 5)], mode="http")
        self.partial = Partial(self.scope, 2, self.raw[2:6], 206, "bytes=2-5", "bytes 2-5/9")

    def verify(self, reason, parts, *, http=False, plan=None, pin=None):
        if plan is None:
            plan = self.web if http else self.plan
        if pin is None:
            pin = self.web_pin if http else self.pin
        result = review(pin, plan, parts)
        self.assertEqual(result["reason"], reason)
        self.assertEqual(result["decision"], "hold")
        self.assertEqual(result["authorized_actions"], [])
        for key in ("payment_authorized", "retry_authorized", "origin_proven"):
            self.assertIs(result[key], False)
        self.assertIs(result["selected_bytes_match"], reason in ("ranges_match", "whole_matches"))
        self.assertIs(result["whole_copy_matches"], reason == "whole_matches")
        json.dumps(result)
        return result

    def test_permutations_and_incomplete_subsets(self):
        for count in range(4):
            for pieces in itertools.permutations(self.items, count):
                ans = self.verify("whole_matches" if count == 3 else "missing_bytes", list(pieces))
                gaps = [list(self.spans[i]) for i, v in enumerate(self.items) if v not in pieces]
                self.assertEqual(ans["missing_ranges"], gaps)
                self.assertEqual(ans["absent_bytes"], 9 - sum(len(r.body) for r in pieces))

    def test_boundary_in_middle_of_codepoint(self):
        for x in self.items[:2]:
            with self.assertRaises(UnicodeDecodeError):
                x.body.decode("utf-8")
        self.assertEqual(self.items[2].body.decode(), "π\n")
        self.verify("whole_matches", self.items)

    def test_extra_gap_outside_selection(self):
        p, pin = remember(self.scope, self.raw, [self.spans[0], self.spans[2]], mode="local")
        a = self.verify("ranges_match", self.items[::2], plan=p, pin=pin)
        self.assertEqual((a["selected_bytes"], a["source_bytes"], a["absent_bytes"]), (5, 9, 0))

    def test_conflicting_duplicates_never_last_writer_wins(self):
        a = self.items[0]
        changed = a._replace(body=b"ab")
        for pair in itertools.permutations((a, changed)):
            r = self.verify("conflicting_evidence", list(pair) + self.items[1:])
            self.assertEqual(r["repeated_starts"], [0])
            self.assertEqual(r["changed_starts"], [0])

    def test_exact_repeat_is_visible(self):
        r = self.verify("conflicting_evidence", self.items * 2)
        self.assertEqual(r["repeated_starts"], [0, 2, 6])
        self.assertEqual(r["changed_starts"], [])

    def test_impostor_order_and_source(self):
        for order, source in ((b"other", b"report/v1"), (b"order:example:7", b"report/v2")):
            different = context(order, source)
            new, _ = remember(different, self.raw, self.spans, mode="local")
            self.verify("unbound_map", self.items, plan=new)
            self.verify("invalid_observation", [self.items[0]._replace(scope=different)])

    def test_context_delimiters(self):
        self.assertNotEqual(context(b"ab", b"c"), context(b"a", b"bc"))
        for wrong in (None, b"", b"x" * 8193, "url"):
            with self.assertRaises(ValueError):
                context(wrong, b"s")

    def test_untrusted_pin_or_bytes(self):
        for bad in ("", True, 0, self.pin.upper(), b"x", "0" * 63):
            self.verify("unbound_map", self.items, pin=bad)
        for bad in (self.plan.decode(), bytearray(self.plan), b"", b"a" * (MAX_MAP + 1)):
            self.verify("unbound_map", self.items, plan=bad)

    def test_noncanonical_map_and_unknown_keys(self):
        for raw in (self.plan + b"\n", b'{"size":9,' + self.plan[1:],
                    encode(dict(json.loads(self.plan), url="ignore")), b"[]", b"\xff",
                    b"[" * 2500 + b"]" * 2500):
            self.verify("invalid_map", [], plan=raw, pin=digest(raw))

    def test_invalid_bounds(self):
        for spans in ([], [(0, True)], [(0, 9)], [(1, 0)], [(-1, 2)], [(0, 2), (2, 3)],
                      [(3, 4), (1, 2)], [(x, x) for x in range(MAX_PIECES + 1)]):
            with self.assertRaises(ValueError):
                remember(self.scope, self.raw, spans, mode="local")

    def test_pinned_invalid_structure(self):
        for field, val in (("size", True), ("mode", "surprise"), ("whole", "z" * 64),
                           ("size", MAX_BYTES + 1), ("spans", [[0, 1]]), ("spans", []),
                           ("spans", [[0.0, 1, digest(b"a")]]), ("scope", None)):
            doc = json.loads(self.plan)
            doc[field] = val
            raw = encode(doc)
            self.verify("invalid_map", [], plan=raw, pin=digest(raw))

    def test_invalid_observations(self):
        bad = self.items[0]
        for parts in ([bad._replace(start=False)], [bad._replace(start=7)],
                      [bad._replace(body=123)], [bad._replace(scope=[0])], [bad] * (2 * MAX_PIECES + 1),
                      [None], (bad,), [tuple(bad)], [self.partial], [tuple.__new__(Saved, ())]):
            self.verify("invalid_observation", parts)

    def test_inconsistent_whole(self):
        plan = encode(dict(json.loads(self.plan), whole=digest(b"other")))
        self.verify("inconsistent_whole", self.items, plan=plan, pin=digest(plan))

    def test_one_byte(self):
        raw, pin = remember(self.scope, b"\x00", [(0, 0)], mode="local")
        self.verify("whole_matches", [Saved(self.scope, 0, b"\x00")], plan=raw, pin=pin)

    def test_one_request_one_reply(self):
        for coding in (None, "identity"):
            r = self.verify("ranges_match", [self.partial._replace(content_encoding=coding)], http=True)
            self.assertEqual(r["selected_bytes"], 4)

    def test_http_never_assembles_even_if_all_bytes_seen(self):
        raw, pin = remember(self.scope, self.raw, self.spans, mode="http")
        items = [Partial(self.scope, a, self.raw[a:b+1], 206, f"bytes={a}-{b}", f"bytes {a}-{b}/9")
                 for a, b in self.spans]
        self.verify("ranges_match", items, plan=raw, pin=pin)

    def test_ignored_range_or_multipart(self):
        for v in (200, "206", 416, 302, 206.0):
            self.verify("invalid_observation", [self.partial._replace(status=v)], http=True)
        for value in ("bytes 2-5/*", "bytes 2-5/10", "bytes 2-5/9, bytes 6-8/9",
                      "bytes 2-6/9", "bytes 2-5/9\n", "", None):
            self.verify("invalid_observation", [self.partial._replace(content_range=value)], http=True)

    def test_request_response_pairing(self):
        for v in ("bytes=2-4", "bytes=2-", "bytes=2-5,6-8", None):
            self.verify("invalid_observation", [self.partial._replace(requested=v)], http=True)
        self.verify("invalid_observation", [self.items[1]], http=True)

    def test_unsupported_coding(self):
        for v in ("br", "gzip", "", "identity,identity", "gzip, identity"):
            self.verify("invalid_observation", [self.partial._replace(content_encoding=v)], http=True)

    def test_long_short_or_wrong_bytes(self):
        for s in (b"", self.partial.body + b"\n", b"abcd", self.raw):
            self.verify("conflicting_evidence", [self.partial._replace(body=s)], http=True)

    def test_paper_navigation_is_internally_consistent(self):
        a = json.loads((HERE / "paper.json").read_bytes())
        self.assertEqual(a["map_sha256"], "7705cd152f6d6caa3ea0baa13592c8382af3e9945279a3f8d2501c1702a87cb8")
        self.assertEqual(a["mapping"]["scope"], context(a["order"].encode(), a["source"].encode()))
        raw = encode(a["mapping"])
        r = self.verify("missing_bytes", [], plan=raw, pin=a["map_sha256"])
        self.assertEqual(r["absent_bytes"], 14432)
        self.assertEqual(r["missing_ranges"], [[348313, 359791], [405866, 408818]])


if __name__ == "__main__":
    unittest.main()
