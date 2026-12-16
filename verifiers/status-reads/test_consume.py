"""Local transactions only, using an invented plan and a fixed-time proof."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, ExitStack
from copy import deepcopy
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from consume import change, example, gate, plan, start, tag
from handoff import billing_revision, compare_handoff, wire


class Review(TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.folder = Path(stack.enter_context(TemporaryDirectory()))
        self.path = self.folder/"one.db"
        self.case, self.doc = example()
        self.ident, self.nonce = start(self.path, self.case)
        self.clock = stack.enter_context(patch.object(gate, "_now", return_value=self.case["now"]))
        self.owner = self.reader()
        self.base = self.owner.inspect()

    def reader(self):
        return gate.BillingReview(self.path, self.ident)

    def finish(self, **updates):
        args = dict(config=plan(self.case), challenge=self.nonce, checkpoint=self.case["checkpoint"])
        result = self.reader().consume(**(args | updates))
        self.assertTrue(result["recorded"])
        for flag in ("authorizes_read", "authorizes_payment", "authorizes_replay",
                     "delivery_proven", "budget_reserved"):
            self.assertIs(result[flag], False)
        return result

    def edit(self, name):
        return change(self.reader(), self.case, self.doc, name)

    def test_unchanged(self):
        self.assertFalse(self.base["history"]["recorded"])
        self.assertEqual(self.finish()["verdict"], "consistent_at_check")
        self.assertEqual(self.reader().inspect()["history"]["verdict"], "consistent_at_check")
        self.assertRaisesRegex(ValueError, "already_consumed", self.finish)

    def test_reordering_before_admission(self):
        # This is the other legitimate control in the original 23 examples.
        case = deepcopy(self.case)
        case["original"]["deferred"].reverse()
        case["workers"].reverse()
        self.path = self.folder/"two.db"
        self.ident, self.nonce = start(self.path, case)
        self.assertEqual(self.finish(config=plan(case))["verdict"], "consistent_at_check")

    def test_no_new_file(self):
        other = self.folder/"absent"
        self.assertRaises(sqlite3.OperationalError, gate.BillingReview(other,self.ident).inspect)
        self.assertFalse(other.exists())
        self.assertRaises(FileExistsError, start, self.path, self.case)

    def test_lost_answer(self):
        self.finish()
        # The return value is gone. The queue now has a third operation.
        self.edit("queued")
        view = self.reader().inspect()
        self.assertNotEqual(view["revision"], view["history"]["revision_sha256"])
        self.assertEqual(view["history"]["verdict"], "consistent_at_check")
        self.assertFalse(view["authorizes_read"])
        self.assertRaisesRegex(ValueError, "already_consumed", self.finish)

    def test_add_then_remove(self):
        self.edit("added_and_removed")
        self.assertEqual(self.owner.inspect()["generation"], 9)
        self.assertTrue(compare_handoff(**self.case)["verified_handoff"])
        self.assertEqual(self.finish()["verdict"], "hold")

    def test_stale_edit(self):
        self.edit("queued")
        obj = self.case["original"]
        self.assertRaisesRegex(ValueError, "stale_editor", self.owner.replace,
                               expected_revision=self.base["revision"], basis=obj["basis"],
                               deferred=obj["deferred"], workers=self.case["workers"])
        self.assertEqual(self.reader().inspect()["generation"], 8)
        self.assertTrue(compare_handoff(**self.case)["verified_handoff"])
        self.assertEqual(self.finish()["verdict"], "hold")

    def test_new_worker(self):
        self.edit("worker_added")
        self.assertNotEqual(self.owner.inspect()["roster"], self.base["roster"])
        self.assertEqual(self.finish()["verdict"], "hold")

    def test_bad_mutation_is_not_a_new_revision(self):
        obj = self.case["original"]
        self.assertRaises(ValueError, self.owner.replace, expected_revision=self.base["revision"],
                          basis=obj["basis"], deferred=obj["deferred"]*2, workers=self.case["workers"])
        self.assertEqual(self.owner.inspect(), self.base)

    def test_wrong_identity_or_challenge(self):
        self.assertRaises(ValueError, gate.BillingReview(self.path,"0"*64).inspect)
        self.assertRaisesRegex(ValueError, "wrong_request", self.finish, challenge="0"*64)
        self.assertEqual(self.reader().inspect(), self.base)

    def test_bad_checkpoint_closes_locally(self):
        self.assertEqual(self.finish(checkpoint=b"{}")["verdict"], "hold")
        self.assertRaisesRegex(ValueError, "already_consumed", self.finish)

    def test_wrong_proof_for_original_challenge(self):
        raw = wire(self.doc["checkpoints"]["queued_after_signing"])
        self.assertEqual(self.finish(checkpoint=raw)["verdict"], "hold")

    def test_age_boundary(self):
        self.clock.return_value = self.case["requested_at"] + self.case["max_age"]
        self.assertEqual(self.finish()["verdict"], "hold")

    def test_tick_during_verification(self):
        self.clock.side_effect = [self.case["now"], self.case["now"]+1]
        self.assertEqual(self.finish()["verdict"], "hold")

    def test_clock_reversal(self):
        self.clock.side_effect = [self.case["now"], self.case["now"]-1]
        self.assertRaisesRegex(ValueError,"clock_rollback",self.finish)
        self.assertEqual(self.reader().inspect(),self.base)

    def test_pinned_fields(self):
        for k in ("batch","principal","seller","order","status_binding","max_age",
                  "public_key","coordinator_key","clock_error","commitment","meter"):
            config = plan(self.case)
            val = config[k]
            config[k] = val+1 if type(val) is int else b"x" if type(val) is bytes else tag("no")
            self.assertRaises(ValueError, self.finish, config=config)
        self.assertEqual(self.owner.inspect(),self.base)

    def test_coordinator_and_provider_must_differ(self):
        config = plan(self.case)
        config["coordinator_key"] = config["public_key"]
        self.assertRaises(ValueError, gate.BillingReview.create, self.folder/"bad", config)

    def test_no_partial_receipt(self):
        # Force an exception after the UPDATE but before COMMIT.
        with patch.object(gate, "_read_result", side_effect=InterruptedError):
            self.assertRaises(InterruptedError, self.finish)
        self.assertEqual(self.reader().inspect(),self.base)

    def test_reader_sees_only_the_previous_commit(self):
        real = gate.compare_handoff
        during = []

        def inspect_before(**args):
            during.append(self.reader().inspect())
            return real(**args)
        with patch.object(gate,"compare_handoff",inspect_before):
            result = self.finish()
        self.assertEqual(during,[self.base])
        self.assertEqual(self.reader().inspect()["history"], result)

    def test_edit_cannot_interleave(self):
        real = gate.compare_handoff
        has_lock, competed = Event(), Event()

        def midway(**args):
            has_lock.set()
            if not competed.wait(4):
                raise RuntimeError("writer never competed")
            return real(**args)

        def other_writer():
            self.assertTrue(has_lock.wait(4))
            # Fail rather than waiting. Test the actual SQLite writer reservation.
            with closing(sqlite3.connect(self.path,timeout=0)) as db:
                try:
                    db.execute("BEGIN IMMEDIATE")
                except sqlite3.OperationalError as exc:
                    if hasattr(exc, "sqlite_errorcode"):
                        self.assertEqual(exc.sqlite_errorcode, sqlite3.SQLITE_BUSY)
                    else:  # Python 3.10
                        self.assertIn("locked", str(exc))
                    competed.set()
                else:
                    db.rollback()
                    self.fail("second writer acquired the lock")
            self.edit("queued")

        with patch.object(gate,"compare_handoff",midway), ThreadPoolExecutor(1) as pool:
            task = pool.submit(other_writer)
            receipt = self.finish()
            task.result(timeout=10)
        self.assertEqual(receipt["revision_sha256"],self.base["revision"])
        self.assertEqual(self.owner.inspect()["history"],receipt)
        self.assertEqual(self.owner.inspect()["generation"],8)

    def test_same_generation_with_new_operation(self):
        # Fault injection only. Even if the queue gained an operation and
        # failed to advance the counter, its contents change the revision.
        scope = self.doc["states"]["queued_without_counter_bump"]
        altered = gate._state(scope["basis"], 7, scope["deferred"], self.case["workers"])
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE handoff SET queue=?", (gate._json(altered),))
        self.assertEqual(self.owner.inspect()["generation"], 7)
        self.assertEqual(self.finish()["verdict"], "hold")

    def test_same_revision_with_new_roster(self):
        # Mutate just the roster, leaving every work field unchanged.
        s = self.case["original"]
        altered = gate._state(s["basis"], 7, s["deferred"], self.case["workers"]+[tag("extra")])
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE handoff SET queue=?", (gate._json(altered),))
        self.assertEqual(self.owner.inspect()["revision"], self.base["revision"])
        self.assertEqual(self.finish()["verdict"], "hold")

    def test_equal_looking_worlds(self):
        # A job hidden outside the shared store has no observable effect.
        self.assertEqual(self.base["revision"],billing_revision(**self.case["original"]))
        one = self.finish()
        self.path = self.folder/"alternate.db"
        self.ident, self.nonce = start(self.path, self.case)
        hidden = self.doc["states"]["queued_after_signing"]
        self.assertNotEqual(billing_revision(**hidden), self.reader().inspect()["revision"])
        self.assertEqual(self.finish(), one)
        self.assertEqual(one["verdict"], "consistent_at_check")
        self.assertFalse(one["delivery_proven"])
