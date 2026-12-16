import unittest
from copy import deepcopy

from handoff import (HERE, START, billing_revision, changes, checkpoint_bytes, compare_handoff,
                     example, generate, json, replay, tag, wire)


class SignedHandoff(unittest.TestCase):
    def setUp(self):
        self.case, self.doc = example()
        self.state = self.case["current"]

    def check(self, reason, **patch):
        x = compare_handoff(**(self.case | patch))
        self.assertEqual(x["reason"], reason)
        ok = reason == "check_and_consume_locally"
        self.assertIs(x["verified_handoff"], ok)
        self.assertEqual(x["action"], "verify_binding_locally" if ok else "hold")
        self.assertEqual(x["batch_step"], x["action"])
        for k in ("authorizes_read", "authorizes_payment", "authorizes_replay",
                  "delivery_proven", "budget_reserved"):
            self.assertIs(x[k], False)
        return x

    def test_comparison(self):
        actual = replay()
        self.assertEqual(actual, json.loads((HERE / "handoff-decisions.json").read_bytes()))
        self.assertEqual(actual, replay(generate()))
        before = actual["earlier_with_caller_revision"]
        self.assertEqual(before["same"]["action"], "verify_binding_locally")
        self.assertEqual(before["queued_after_signing"]["reason"], "different_revision")
        results = actual["with_signed_handoff"]
        self.assertEqual(len(results), 23)
        self.assertEqual([k for k, v in results.items() if v["action"] != "hold"],
                         ["same", "reordered"])
        for label, patch in changes(self.doc).items():
            self.check(results[label]["reason"], **patch)

    def test_all_independent_snapshots(self):
        states = self.doc["states"]
        for a in states:
            for b in states:
                for c in states:
                    if a != "same":
                        reason = "different_revision"
                    elif b != "same":
                        reason = "different_live_revision"
                    elif c != "same":
                        reason = "different_local_revision"
                    else:
                        reason = "check_and_consume_locally"
                    self.check(reason, original=states[a], current=states[c],
                               checkpoint=wire(self.doc["checkpoints"][b]))

    def test_same_fee_later_operation(self):
        newly = self.doc["states"]["queued_without_counter_bump"]
        self.assertEqual(self.state["generation"], newly["generation"])
        self.assertEqual(self.state["deferred"], newly["deferred"][:-1])
        x = self.check("different_live_revision",
                       **changes(self.doc)["queued_without_counter_bump"])
        self.assertIs(x["verified_completion"], True)
        self.assertEqual(x["latest_settlement_provider"], START + 119)
        self.check("different_local_revision", current=newly)
        self.check("missing_checkpoint", current=newly, checkpoint=None)

    def test_missing_and_invalid(self):
        for state in (None, {}, [], dict(self.state, extra=1)):
            self.check("missing_work_state", current=state)
            self.check("different_revision", original=state)
        for k in ("requested_at", "max_age", "challenge", "coordinator_key", "checkpoint"):
            x = compare_handoff(**{a: b for a, b in self.case.items() if a != k})
            self.assertEqual(x["action"], "hold")
        for g in (False, True, "7", 7.0, -1, 2**53):
            self.check("invalid_revision_inputs", current=dict(self.state, generation=g))

    def test_explicit_empty_and_bound(self):
        a = self.state["deferred"][0]
        empty = dict(self.state, deferred=[])
        self.assertNotEqual(billing_revision(**empty), billing_revision(**dict(empty, deferred=[a])))
        self.check("different_local_revision", current=empty)
        ids = [dict(a, id=tag(str(i))) for i in range(129)]
        self.check("different_local_revision", current=dict(empty, deferred=ids[:128]))
        for bad in (ids, {}, "", None, 0):
            self.check("invalid_deferred_set", current=dict(empty, deferred=bad))
        for bad in (None, [], dict(a, extra=False), dict(a, id="x"), dict(a, revision=1)):
            self.check("invalid_deferred", current=dict(empty, deferred=[bad]))
        self.check("duplicate_deferred", current=dict(empty, deferred=[a, dict(a, revision=tag("new"))]))

    def test_checkpoint_errors(self):
        d = self.doc["checkpoints"]["same"]
        self.check("missing_checkpoint", checkpoint=None)
        for bad in (True, wire(d).decode(), b'{"terms":0,' + wire(d)[1:], b"X"*8193,
                    wire([d]), wire(dict(d, extra=0)), wire(dict(d, terms={"at": 0}))):
            x = compare_handoff(**(self.case | {"checkpoint": bad}))
            self.assertEqual(x["action"], "hold")
        for bad in (None, 0, "", "11"*64, "f"*127, d["signature"].upper()):
            self.check("bad_checkpoint_signature", checkpoint=wire(dict(d, signature=bad)))
        for k in d["terms"]:
            t = deepcopy(d)
            t["terms"][k] = START+53 if k == "observed_at" else tag("changed")
            self.check("bad_checkpoint_signature", checkpoint=wire(t))
            t["terms"].pop(k)
            self.assertRaises(ValueError, checkpoint_bytes, t["terms"])

    def test_separate_keys_and_exact_bytes(self):
        self.check("roles_must_differ", coordinator_key=self.case["public_key"])
        self.check("bad_checkpoint_signature", coordinator_key=bytes.fromhex(tag("wrong key")))
        self.check("different_commitment", commitment=b" " + self.case["commitment"])
        self.check("different_ceiling", ceiling=b" " + self.case["ceiling"])
        self.check("bad_signature", public_key=self.case["coordinator_key"])

    def test_clock_and_previous_holds(self):
        self.check("check_and_consume_locally", max_age=2)
        for bad in (True, 1.0, False, 0, 1, 61, None):
            self.check("stale_challenge", max_age=bad)
        self.check("stale_challenge", requested_at=START+55)
        self.check("checkpoint_outside_request", **changes(self.doc)["old"])
        self.check("checkpoint_outside_request", **changes(self.doc)["future"])
        self.check("outside_batch_window", last_possible_settlement_local=START+119)
        self.check("missing_settlement_bound", last_possible_settlement_local=None)
        self.check("status_held", meter="unknown")
        self.check("different_workers", workers=self.case["workers"][:1])
        self.check("missing_commitment", commitment=None)
        self.check("different_challenge", challenge=tag("new"))
