"""Synthetic only. Python 3.10+ standard library."""
from copy import deepcopy
from itertools import permutations
import json
from pathlib import Path
import sys
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "sdk"))
from agentguild_payout_window import compare, compare_json


def change(data, path, value):
    copy = deepcopy(data)
    keys = [int(k) if k.isdigit() else k for k in path.split(".")]
    node = copy
    for key in keys[:-1]:
        node = node[key]
    node[keys[-1]] = value
    return copy


class WindowTests(unittest.TestCase):
    def setUp(self):
        v = json.loads((HERE / "window.json").read_text())
        self.data, self.expected = v["input"], v["expected"]

    def checked(self, sample):
        snapshot = deepcopy(sample)
        result = compare(sample)
        self.assertEqual(snapshot, sample)
        self.assertIs(result["authorizes_payment"], False)
        self.assertIs(result["authorizes_replay"], False)
        self.assertIs(result["authorizes_refund"], False)
        return result

    def hold(self, sample):
        result = self.checked(sample)
        self.assertEqual(result["state"], "hold")
        self.assertEqual(set(result), {"state", "reason", "authorizes_replay",
                                      "authorizes_payment", "authorizes_refund"})

    def reject(self, fields):
        for k, v in fields:
            with self.subTest(key=k, value=v):
                self.hold(change(self.data, k, v))

    def test_reference(self):
        self.assertEqual(self.checked(self.data), self.expected)

    def test_json(self):
        raw = json.dumps(self.data).encode()
        self.assertEqual(compare_json(raw), self.expected)
        for wrong in [raw[:-1], b"\xfe\xee", None, raw.decode(), b"[" * 8000 + b"]" * 8000,
                      raw + b" " * 2_000_000, b'{"start": 1, ' + raw[1:],
                      raw.replace(b'"at": 90', b'"at":1, "at":90', 1),
                      raw.replace(b'"at": 90', b'"at":90.0', 1),
                      raw.replace(b'"at": 90', b'"at":NaN', 1),
                      raw.replace(b'"at": 90', b'"at":-0', 1),
                      raw.replace(b'"at": 90', b'"at":' + b'9' * 80000, 1)]:
            self.assertEqual(compare_json(wrong)["reason"], "encoding")

    def test_sources_must_resolve_to_the_recipient(self):
        self.reject([("observations.0.kind", "receipt"), ("observations.1.kind", "block"),
                     ("observations.1.recipient", "a"), ("observations.0.sender", "wrong"),
                     ("observations.1.kind", "unknown"), ("observations.2.i", 2),
                     ("observations.0.tx", "Y"), ("observations.2.atomic", "22")])

    def test_all_observation_orders(self):
        for version in permutations(self.data["observations"]):
            self.assertEqual(compare(dict(self.data, observations=list(version))), self.expected)

    def test_eight_views(self):
        d = self.data
        self.assertEqual(self.checked(dict(d, observations=d["observations"] * 8)),
                         dict(self.expected, observations=48, repeated=44))

    def test_no_proof(self):
        result = self.checked(dict(self.data, bindings=[]))
        self.assertEqual(result, dict(self.expected, linked=0, unlinked_awards=list("ABCD"),
                                      unlinked_events=4, prior_awards_received="0",
                                      received_without_link="33", current_awards_received="0",
                                      current_awards_received_later="0", current_awards_without_link="33"))

    def test_new_evidence(self):
        self.data["bindings"].append(dict(award="D", tx="Y", block="two", index=4, verified=True))
        self.assertEqual(self.checked(self.data),
                         dict(self.expected, linked=4, unlinked_awards=[], unlinked_events=0,
                              received_without_link="0", current_awards_received="22",
                              current_awards_without_link="0"))

    def test_repeated_proof(self):
        self.data["bindings"] *= 4
        self.assertEqual(self.checked(self.data), self.expected)

    def test_same_event_two_awards(self):
        self.data["awards"].append(dict(self.data["awards"][0], award="new"))
        self.data["bindings"].append(dict(self.data["bindings"][0], award="new"))
        self.hold(self.data)

    def test_same_award_different_events(self):
        self.data["receipts"][1]["logs"][0]["recipient"] = "a"
        self.data["observations"][4]["recipient"] = "a"
        self.data["bindings"].append(dict(award="A", tx="Y", block="two", index=4, verified=True))
        self.hold(self.data)

    def test_shift_window(self):
        later = self.checked(dict(self.data, start=200, end=250))
        self.assertEqual(later["awarded"], "0")
        self.assertEqual(later["received"], "11")
        self.assertEqual(later["prior_awards_received"], "11")
        earlier = self.checked(dict(self.data, start=0, end=100))
        self.assertEqual(earlier["awarded"], "11")
        self.assertEqual(earlier["received"], "0")
        self.assertEqual(earlier["current_awards_received_later"], "11")

    def test_accounting_identities(self):
        for start in [0, 90, 99, 100, 101, 151, 199, 200, 201]:
            for end in [90, 100, 151, 199, 200, 250]:
                if start >= end:
                    continue
                for mask in range(8):
                    bind = [v for i, v in enumerate(self.data["bindings"]) if mask & (1 << i)]
                    r = compare(dict(self.data, start=start, end=end, bindings=bind))
                    common = int(r["current_awards_received"])
                    self.assertEqual(int(r["received"]), common + int(r["prior_awards_received"])
                                     + int(r["received_without_link"]))
                    self.assertEqual(int(r["awarded"]), common + int(r["current_awards_received_later"])
                                     + int(r["current_awards_without_link"]))

    def test_unlinked_only(self):
        d = dict(self.data, receipts=[], bindings=[], observations=[])
        r = self.checked(d)
        self.assertEqual((r["received"], r["current_awards_without_link"]), ("0", "33"))
        self.assertEqual(r["unlinked_awards"], list("ABCD"))

    def test_receipts_only(self):
        d = dict(self.data, awards=[], bindings=[])
        r = self.checked(d)
        self.assertEqual((r["received_without_link"], r["awarded"]), ("33", "0"))

    def test_untrusted_scope(self):
        self.reject([("receipts.1.height", 7), ("receipts.1.block", "one"),
                     ("receipts.2.height", 2), ("receipts.2.at", 251),
                     ("receipts.0.at", 99), ("receipts.0.chain", "other"),
                     ("receipts.1.asset", "other"), ("receipts.0.tx", "Y"),
                     ("receipts.0.logs.2.index", 4), ("receipts.0.logs.1.index", 1),
                     ("receipts.0.logs.2.unrelated", 1),
                     ("receipts.0.logs.0.sender", "a"), ("receipts.2.logs", [])])
        for k in ("complete", "final", "success"):
            self.reject([("receipts.0." + k, v) for v in [False, "true", 1, None]])

    def test_same_block(self):
        # Assign Y to block one, starting immediately after X.
        y = self.data["receipts"][1]
        y.update(block="one", height=7, at=100)
        self.assertEqual(self.checked(self.data), self.expected)
        for log in y["logs"]:
            log["index"] -= 1
        self.data["observations"][4]["i"] -= 1
        self.hold(self.data)

    def test_binding_checks(self):
        self.reject([("bindings.0.verified", 1), ("bindings.0.verified", False),
                     ("bindings.0.award", "unknown"), ("bindings.1.index", 1),
                     ("bindings.2.block", "two"), ("bindings.1.block", "missing"),
                     ("bindings.0.tx", "none"), ("awards.0.recipient", "b"),
                     ("awards.0.sender", "unknown"), ("awards.1.atomic", "12"),
                     ("awards.0.at", 101), ("awards.3.at", 251),
                     ("awards.1.award", "A"), ("awards.0.verified", False)])

    def test_malformed(self):
        for obj in [1, None, {}, dict(self.data, extra=False), [], "untrusted"]:
            self.hold(obj)
        for raw in [True, 11, 11.0, "0", "011", "-11", "11.0", "11\n", "１１", str(2**256)]:
            self.hold(change(self.data, "awards.3.atomic", raw))
        self.reject([("as_of", 199), ("start", 200), ("start", -1), ("end", 100),
                     ("observations.0.i", True), ("observations.0.i", -1), ("start", "100"),
                     ("observations.0.i", 2**53), ("observations.0.kind", []),
                     ("observations", self.data["observations"][:-1]), ("chain", {}),
                     ("awards.0.award", "=calc"), ("receipts.2.block", "bad value"),
                     ("observations", [{}] * 8193)])

    def test_large_amount(self):
        huge = str(2**256 - 1)
        self.data["awards"][3]["atomic"] = huge
        result = self.checked(self.data)
        self.assertEqual(result["awarded"], str(2**256 + 21))
        self.assertEqual(result["current_awards_without_link"], huge)

    def test_block_position_above_safe_range(self):
        self.reject([("bindings.0.index", 2**53), ("receipts.1.logs.0.index", 2**53),
                     ("receipts.0.height", 2**53), ("awards.0.at", 2**53)])


if __name__ == "__main__":
    unittest.main()
