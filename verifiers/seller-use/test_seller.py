"""Tests of the entire narrow effect, a seller-local fictional status copy."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, ExitStack
from copy import deepcopy
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from example import change, example, gate, plan, prepare, seller, start, tag
from race import reserved


class AtUse(TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.folder = Path(stack.enter_context(TemporaryDirectory()))
        self.path = self.folder/"seller.db"
        self.c, self.data = example()
        self.t = self.c["now"]
        self.identity, self.pin, self.args, self.policy = prepare(self.path)
        self.clock = stack.enter_context(patch.object(gate, "_now", return_value=self.t))
        self.journal = gate.BillingReview(self.path, self.identity)
        self.past = self.journal.inspect()

    def reader(self):
        return seller.SellerUse(self.path, self.identity, self.pin)

    def check(self, response):
        self.assertFalse(response["authorized_actions"])
        for key in ("authorizes_read", "authorizes_payment", "authorizes_replay",
                    "budget_reserved", "delivery_proven", "remote_authority"):
            self.assertIs(response[key], False)

    def apply(self, **override):
        result = self.reader().use(**(self.args | override))
        self.check(result)
        return result["outcome"]

    def history(self):
        state = self.reader().inspect()
        self.check(state)
        return state["copy_position"], state["withdrawal_position"]

    def test_happy_path(self):
        self.assertEqual(self.history(), (None, None))
        self.assertEqual(self.apply(), "copied_locally")
        self.assertEqual(self.history(), (1, None))
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT copied FROM seller_use").fetchall(), [("waiting",)])
        self.assertEqual(self.past, self.journal.inspect())

    def test_used_once(self):
        self.apply()
        for _ in range(5):
            self.assertEqual(self.apply(), "history_only")
        self.assertEqual(self.history(), (1, None))

    def test_original_challenge_already_consumed(self):
        self.assertEqual(self.apply(), "copied_locally")
        with self.assertRaisesRegex(ValueError, "already_consumed"):
            self.journal.consume(config=self.args["config"], challenge=self.args["challenge"],
                                 checkpoint=self.args["checkpoint"])

    def test_withdraw_before_use(self):
        old = self.journal.inspect()
        self.assertEqual(self.reader().withdraw()["outcome"], "withdrawn")
        self.assertEqual(self.apply(), "superseded")
        self.assertEqual(self.history(), (None, 1))
        self.assertEqual(self.reader().withdraw()["outcome"], "already_withdrawn")
        # Exact same correct historical record. A caller reading just this
        # record cannot infer whether the seller would copy anything.
        self.assertEqual(self.journal.inspect(), old)

    def test_withdraw_after_use(self):
        self.apply()
        self.reader().withdraw()
        self.assertEqual(self.history(), (1, 2))
        self.assertEqual(self.apply(), "history_only")
        self.assertEqual(self.reader().withdraw()["outcome"], "already_withdrawn")
        self.assertEqual(self.history(), (1, 2))

    def test_same_request_without_its_policy(self):
        p = self.folder/"unapproved"
        i, pin, args, _ = prepare(p, install=False)
        self.assertEqual(gate.BillingReview(p, i).inspect()["history"]["verdict"], "consistent_at_check")
        with self.assertRaises(sqlite3.OperationalError):
            seller.SellerUse(p, i, pin).use(**args)

    def test_denied_review(self):
        p = self.folder/"denied"
        i, challenge = start(p, self.c)
        owner = gate.BillingReview(p, i)
        r = owner.consume(config=plan(self.c), challenge=challenge, checkpoint=b"wrong")
        self.assertEqual(r["verdict"], "hold")
        policy = dict(self.policy, identity=i)
        with self.assertRaisesRegex(ValueError, "no_prior_review"):
            seller.SellerUse(p, i, seller.policy_pin(policy)).install(policy)

    def test_missing_review(self):
        p = self.folder/"pending"
        i, _ = start(p, self.c)
        pol = dict(self.policy, identity=i)
        with self.assertRaisesRegex(ValueError, "no_prior_review"):
            seller.SellerUse(p, i, seller.policy_pin(pol)).install(pol)

    def test_never_create_missing_authority(self):
        p = self.folder/"absent"
        with self.assertRaises(sqlite3.OperationalError):
            seller.SellerUse(p, self.identity, self.pin).use(**self.args)
        self.assertFalse(p.exists())

    def test_no_reinstallation(self):
        self.reader().withdraw()
        with self.assertRaises(sqlite3.OperationalError):
            self.reader().install(self.policy)
        self.assertEqual(self.history(), (None, 1))

    def test_contact_role_and_order(self):
        for key in ("worker", "request", "challenge"):
            with self.assertRaisesRegex(ValueError, "wrong_request"):
                self.apply(**{key: tag("another")})
        for k in ("seller", "order", "batch", "principal"):
            with self.assertRaisesRegex(ValueError, "wrong_request"):
                self.apply(config=dict(self.args["config"], **{k: tag("foreign")}))
        self.assertEqual(self.history(), (None, None))

    def test_earlier_valid_key_cannot_replace_grant(self):
        other = self.args["config"]["workers"][1]
        with self.assertRaisesRegex(ValueError, "wrong_request"):
            self.apply(worker=other)

    def test_other_seller_policy(self):
        for key in ("seller", "order"):
            p = self.folder/key
            identity, pin, args, _ = prepare(p, override={key: tag("another")})
            with self.assertRaisesRegex(ValueError, "wrong_request"):
                seller.SellerUse(p, identity, pin).use(**args)

    def test_separate_request(self):
        with self.assertRaisesRegex(ValueError, "wrong_request"):
            self.apply(checkpoint=self.args["checkpoint"]+b" ")
        self.assertEqual(self.history(), (None, None))

    def test_immutable_terms(self):
        for key in ("read_budget", "clock_error", "max_age", "session_until"):
            cfg = deepcopy(self.args["config"])
            cfg[key] += 1
            with self.assertRaisesRegex(ValueError, "wrong_request"):
                self.apply(config=cfg)
        self.assertEqual(self.history(), (None, None))

    def test_unsupported_policy(self):
        for key, v in (("until", 0), ("until", True), ("identity", "bad"),
                       ("request", ""), ("fixture", "release"), ("schema", "other")):
            with self.assertRaises(ValueError):
                seller.policy_pin(dict(self.policy, **{key: v}))
        with self.assertRaises(ValueError):
            seller.policy_pin(dict(self.policy, extra=1))

    def test_grant_pin_and_db_identity(self):
        for ident, pin in ((tag("other"), self.pin), (self.identity, tag("other"))):
            with self.assertRaises(ValueError):
                seller.SellerUse(self.path, ident, pin).use(**self.args)
        self.assertEqual(self.history(), (None, None))

    def test_altered_approval(self):
        with self.assertRaisesRegex(ValueError, "wrong_policy"):
            self.reader().install(dict(self.policy, fixture="finished"))

    def test_edit_queues(self):
        change(self.journal, self.c, self.data, "queued")
        self.assertEqual(self.apply(), "stale_review")
        self.assertEqual(self.history(), (None, None))

    def test_back_to_same_terms(self):
        change(self.journal, self.c, self.data, "added_and_removed")
        self.assertEqual(self.journal.inspect()["generation"], 9)
        self.assertEqual(self.apply(), "stale_review")

    def test_roster_changed(self):
        change(self.journal, self.c, self.data, "worker_added")
        self.assertEqual(self.apply(), "stale_review")

    def test_worker_absent_at_installation(self):
        with self.assertRaisesRegex(ValueError, "not_installable"):
            prepare(self.folder/"wrong_worker", override={"worker": tag("not-on-list")})

    def test_changed_proof_evaluation(self):
        with patch.object(gate, "compare_handoff", return_value={"verified_handoff": False}):
            self.assertEqual(self.apply(), "stale_review")
        self.assertEqual(self.history(), (None, None))

    def test_still_present_but_too_late(self):
        self.clock.return_value = self.t+1
        self.assertLess(self.t+1+self.c["clock_error"], self.policy["until"])
        self.assertEqual(self.apply(), "stale_review")

    def test_exact_policy_deadline_including_clock_uncertainty(self):
        path = self.folder/"new"
        ident, pin, args, _ = prepare(path, until=self.t+self.c["clock_error"])
        self.assertEqual(seller.SellerUse(path, ident, pin).use(**args)["outcome"], "expired")

    def test_rollback(self):
        self.clock.return_value = self.t-1
        with self.assertRaisesRegex(ValueError, "clock_rollback"):
            self.apply()
        self.assertEqual(self.history(), (None, None))

    def test_tick_before_and_after_effect(self):
        for sequence in ([self.t, self.t+1], [self.t, self.t, self.t+1],
                         [self.t, self.t, self.t-1]):
            with patch.object(gate, "_now", side_effect=sequence):
                with self.assertRaisesRegex(ValueError, "time_moved"):
                    self.apply()
            self.assertEqual(self.history(), (None, None))

    def test_reader_before_commit_sees_old_copy(self):
        real = seller._record
        seen = []
        def observe(db, now):
            real(db, now)
            seen.append(self.history())
        with patch.object(seller, "_record", observe):
            self.apply()
        self.assertEqual(seen, [(None, None)])
        self.assertEqual(self.history(), (1, None))

    def test_injected_failure_after_write(self):
        original = seller._record
        def stop(db, at):
            original(db, at)
            raise InterruptedError("lost")
        with patch.object(seller, "_record", stop):
            with self.assertRaises(InterruptedError):
                self.apply()
        self.assertEqual(self.history(), (None, None))

    def test_writer_cannot_cut_between_revalidation_and_copy(self):
        inside, blocked = Event(), Event()
        original = seller._record
        def pause(db, at):
            inside.set()
            if not blocked.wait(5):
                raise RuntimeError("no contender")
            original(db, at)
        def supersede():
            self.assertTrue(inside.wait(5))
            self.assertTrue(reserved(self.path))
            blocked.set()
            return self.reader().withdraw()
        with patch.object(seller, "_record", pause), ThreadPoolExecutor(1) as pool:
            other = pool.submit(supersede)
            self.assertEqual(self.apply(), "copied_locally")
            self.assertEqual(other.result(timeout=8)["outcome"], "withdrawn")
        self.assertEqual(self.history(), (1, 2))

    def test_simultaneous_requests(self):
        with ThreadPoolExecutor(8) as pool:
            replies = list(pool.map(lambda _: self.apply(), range(8)))
        self.assertEqual(replies.count("copied_locally"), 1)
        self.assertEqual(replies.count("history_only"), 7)

    def test_bad_policy_on_disk(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE seller_use SET fixture='finished'")
        with self.assertRaisesRegex(ValueError, "policy_changed"):
            self.apply()

    def test_changed_review_on_disk(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE handoff SET reviewed=?", (tag("other"),))
        with self.assertRaisesRegex(ValueError, "history_changed"):
            self.apply()

    def test_bad_order(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE seller_use SET withdrawn_seq=2")
        with self.assertRaisesRegex(ValueError, "impossible_sequence"):
            self.apply()

    def test_guard_history_after_local_use(self):
        self.apply()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE seller_use SET copied=NULL")
        with self.assertRaisesRegex(ValueError, "impossible_copy"):
            self.reader().inspect()

    def test_recovery(self):
        self.apply()
        self.assertEqual(self.reader().inspect(recover=True), self.reader().inspect())
        with self.assertRaisesRegex(ValueError, "recovery_flag"):
            self.reader().inspect(recover=1)

    def test_hidden_work_is_still_hidden(self):
        # Two synthetic authorities receive exactly the same observations.
        # A deliberately undisclosed operation cannot change their verdict.
        outcomes = []
        for unseen in ([], [tag("additional")]):
            path = self.folder/("separate"+str(len(unseen)))
            identity, pin, args, _ = prepare(path)
            outcomes.append(seller.SellerUse(path, identity, pin).use(**args))
        self.assertEqual(outcomes[0], outcomes[1])
        self.assertFalse(outcomes[1]["remote_authority"])
