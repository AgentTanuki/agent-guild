import itertools
import unittest
from copy import deepcopy
from hashlib import sha256

from completion import HERE, START, cases, compare_completion, json, replay, setup, tag, wire
from agentguild_completion import completion_bytes, workers_digest
from agentguild_batch_terms import signing_bytes
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


class Completion(unittest.TestCase):
    def setUp(self):
        self.a = setup()

    def check(self, reason, **changes):
        result = compare_completion(**(self.a | changes))
        self.assertEqual(result["reason"], reason)
        ok = reason == "check_current_binding"
        self.assertIs(result["verified_completion"], ok)
        self.assertEqual(result["action"], "verify_binding_locally" if ok else "hold")
        self.assertEqual(result["batch_step"], result["action"])
        for name in ("authorizes_read", "authorizes_payment", "authorizes_replay",
                     "delivery_proven", "budget_reserved"):
            self.assertIs(result[name], False)
        return result

    def test_saved(self):
        out = replay()
        self.assertEqual(out, json.loads((HERE / "completion-decisions.json").read_bytes()))
        for label, expected in {
            "known_finish_118": "check_current_binding",
            "known_finish_119": "outside_batch_window",
            "start_118": "status_held",
            "start_118_later_card": "outside_batch_window",
            "estimated_finish": "missing_settlement_bound",
            "ceiling_only": "missing_commitment",
            "add_order": "different_batch",
            "add_worker": "different_workers",
            "change_revision": "different_revision",
            "same_scope": "check_current_binding",
        }.items():
            self.check(expected, **cases()[label])
        self.assertEqual(out["known_finish_118"], out["same_scope"])
        self.assertEqual(out["start_118"]["status_reason"], "outside_window")
        self.assertEqual(out["start_118_later_card"]["status_step"], "verify_binding_locally")

    def test_exhaust_clock_boundaries(self):
        # Relative error is added once to each independent latest *completion*.
        for now, skew, duration, latest in itertools.product(
                range(51, 61), range(4), range(1, 7), (52, 58, 61, 115, 116, 117, 118, 119, 120)):
            if now + duration + skew >= 60:
                why = "status_held"
            elif latest < now + duration:
                why = "settlement_before_read_deadline"
            elif latest + skew >= 120:
                why = "outside_batch_window"
            else:
                why = "check_current_binding"
            r = self.check(why, now=START+now, clock_error=skew, read_budget=duration,
                           last_possible_settlement_local=START+latest)
            if why == "check_current_binding":
                self.assertEqual(r["latest_read_provider"], START+now+duration+skew)
                self.assertEqual(r["latest_settlement_provider"], START+latest+skew)

    def test_window_overrides(self):
        self.check("outside_batch_window", ceiling_trusted_until=START+119)
        self.check("status_held", session_until=START+59)
        self.check("status_held", trusted_until=START+59)
        self.check("status_held", meter="unknown")
        self.check("status_held", meter="changed")
        self.check("status_held", now=START)

    def test_bound_not_inferred(self):
        self.a.pop("last_possible_settlement_local")
        self.check("missing_settlement_bound")
        for v in (None, True, "118", 1800000118.0, -1, 0):
            self.check("missing_settlement_bound", last_possible_settlement_local=v)

    def test_worker_change_and_duplicates(self):
        a, b = self.a["workers"]
        self.check("different_workers", workers=[a])
        self.check("different_workers", workers=[b, tag("replacement")])
        for bad in ([a, a], [a, b, b], [a, "b"], None, [], "ab",
                    [tag(str(i)) for i in range(129)]):
            self.check("invalid_workers", workers=bad)
        self.assertEqual(workers_digest([a, b]), workers_digest((b, a)))

    def test_unchanged_displayed_price(self):
        rows = deepcopy(self.a["rows"])
        rows[1]["quoted_atomic"] = "11096"
        self.check("different_batch", rows=rows)
        self.check("different_batch", principal=tag("other"))
        self.check("different_batch", seller=tag("other"))
        self.check("different_batch", batch=tag("other"))
        self.check("different_revision", revision=None)
        self.check("different_revision", revision=self.a["revision"].upper())

    def test_modified_commitment(self):
        for key in ("clock", "cutoff", "finality", "revision_sha256"):
            d = json.loads(self.a["commitment"])
            del d["terms"][key]
            self.check("incomplete_commitment", commitment=wire(d))
        for field, value in [("clock", "coordinator"), ("cutoff", "evaluated_before_expiry"),
                             ("finality", "immediate_only")]:
            d = json.loads(self.a["commitment"])
            d["terms"][field] = value
            self.check("unsupported_" + field, commitment=wire(d))

    def test_binding_cannot_be_replaced(self):
        d = json.loads(self.a["commitment"])
        d["terms"]["revision_sha256"] = tag("fake")
        self.check("bad_commitment_signature", commitment=wire(d), revision=tag("fake"))
        self.check("different_ceiling", ceiling=self.a["ceiling"] + b" ")
        self.check("bad_signature", public_key=bytes(32))
        self.check("missing_pinned_key", public_key=None)

    def test_valid_but_unrelated_signatures(self):
        k = Ed25519PrivateKey.generate()
        c = json.loads(self.a["ceiling"])
        c["signature"] = k.sign(signing_bytes(c["terms"], c["binding_sha256"])).hex()
        self.a.update(ceiling=wire(c), public_key=k.public_key().public_bytes_raw())
        self.check("bad_commitment_signature")
        d = json.loads(self.a["commitment"])
        d["signature"] = k.sign(completion_bytes(d["terms"])).hex()
        self.check("different_ceiling", commitment=wire(d))
        d["terms"]["ceiling_sha256"] = sha256(self.a["ceiling"]).hexdigest()
        d["signature"] = k.sign(completion_bytes(d["terms"])).hex()
        self.check("check_current_binding", commitment=wire(d))

    def test_malformed(self):
        for raw in (b"[]", b"null", b'{"terms":1,"terms":2}', bytes(8193),
                    b"{", "text", {}, b"{}", b"[" * 8000):
            self.check("invalid_commitment", commitment=raw)
        for raw in ("", "g"*128, "A"*128, None, 7):
            d = json.loads(self.a["commitment"])
            d["signature"] = raw
            self.check("bad_commitment_signature", commitment=wire(d))


if __name__ == "__main__":
    unittest.main()
