"""Safety and availability controls for the seller-side snapshot experiment."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from experiment import ACCOUNT, T, REQUEST, context, inspect, prepare, read
from first_status import FirstStatus, Hold, scope
from agentguild_status_terms import signing_bytes


class Snapshot(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "orders.db"
        self.pin = FirstStatus.create(self.path)
        self.store = FirstStatus(self.path, self.pin)
        self.ctx = context(0)
        self.key = Ed25519PrivateKey.generate()
        self.pub = self.key.public_key().public_bytes_raw()
        self.offer = prepare(self.store, 0, self.key)
        clock = patch("first_status._now", return_value=T+54)
        self.clock = clock.start()
        self.addCleanup(clock.stop)

    def run_read(self, **kw):
        return read(self.store, self.ctx, **kw)

    def empty(self):
        with self.assertRaises(Hold):
            self.run_read(cached_only=True)

    def test_original_key_no_task_id(self):
        self.assertNotIn("task_id", self.ctx)
        body, fresh = self.run_read()
        self.assertTrue(fresh)
        result = json.loads(body)
        self.assertEqual(result["snapshot"]["task_id"],
                         self.store.lookup(ACCOUNT, self.ctx["operation"], REQUEST)["task_id"])
        self.assertFalse(result["authorizes_replay"] or result["authorizes_payment"] or
                         result["delivery_proven"])

    def test_no_pay_even_for_a_larger_cap(self):
        for cap in (None, "00", "0.0", "-1", 0, 1, False, b"0", "20000"):
            with self.assertRaises(Hold):
                self.run_read(exact_cap=cap)
        self.empty()

    def test_no_public_access(self):
        for v in (None, False, b"", b"other", ACCOUNT.decode()):
            with self.assertRaises(Hold):
                self.run_read(authenticated_principal=v)
        self.empty()

    def test_no_impersonation_with_own_session(self):
        with self.assertRaises(Hold):
            read(self.store, dict(self.ctx, principal=b"other"), authenticated_principal=b"other")
        self.empty()

    def test_invalid_mode(self):
        for v in ("false", 0, 1, None):
            with self.assertRaises(Hold):
                self.run_read(cached_only=v)
        self.empty()

    def test_cached_only_never_consumes_a_slot(self):
        self.empty()
        _, fresh = self.run_read()
        self.assertTrue(fresh)

    def test_no_other_binding(self):
        for name, value in self.ctx.items():
            changed = "00"*32 if name == "request_sha256" else b"X"+value[1:]
            self.assertNotEqual(changed, value)
            bad = {**self.ctx, name:changed}
            with self.assertRaises(Hold):
                read(self.store, bad)
            self.assertFalse(inspect(self.offer, self.pub, bad)["signed_zero_price"])
        self.empty()

    def test_reissue_cannot_extend_the_window(self):
        for period in (60, 180):
            with self.assertRaises(Hold):
                self.store.issue(context=self.ctx, starts_at=T, expires_at=T+period)
        self.assertTrue(self.run_read()[1])

    def test_scope_rotation_cannot_create_a_second_slot(self):
        self.run_read()
        with self.assertRaises(Hold):
            self.store.issue(context=dict(self.ctx, target=b"new"), starts_at=T, expires_at=T+600)

    def test_unadmitted(self):
        with self.assertRaises(Hold):
            self.store.issue(context=context(3), starts_at=T, expires_at=T+60)

    def test_wrong_request_on_issuance(self):
        self.store.admit(ACCOUNT, context(1)["operation"], b"different")
        with self.assertRaises(Hold):
            self.store.issue(context=context(1), starts_at=T, expires_at=T+60)

    def test_foreclosed(self):
        self.store.close_if_absent(ACCOUNT, context(2)["operation"], REQUEST)
        with self.assertRaises(Hold):
            self.store.issue(context=context(2), starts_at=T, expires_at=T+60)

    def test_time_types(self):
        for bad in (None, True, False, "1", 1.5, -1, 253402300800):
            with self.assertRaises(Hold):
                self.run_read(session_until=bad)
            with self.assertRaises(Hold):
                self.store.issue(context=self.ctx, starts_at=T, expires_at=bad)
        self.empty()

    def test_right_open_window(self):
        for offset in (-1, 60, 90):
            self.clock.return_value = T+offset
            with self.assertRaises(Hold):
                self.run_read()
        self.clock.return_value = T
        body, _ = self.run_read()
        self.clock.return_value = T+59
        self.assertEqual(self.run_read(), (body, False))
        self.clock.return_value = T+60
        with self.assertRaises(Hold):
            self.run_read(cached_only=True)

    def test_session_closed(self):
        self.run_read()
        with self.assertRaises(Hold):
            self.run_read(session_until=T+54)

    def test_short_budget(self):
        a = inspect(self.offer, self.pub, self.ctx)
        b = inspect(self.offer, self.pub, self.ctx, second=55)
        self.assertEqual(a["must_finish_before"], T+60)
        self.assertEqual(b["reason"], "insufficient_time")
        self.assertFalse(any(x["authorizes_read"] or x["authorizes_payment"] or x["authorizes_replay"]
                             for x in (a, b)))

    def test_unsigned(self):
        self.assertFalse(inspect(b'{"first":"free"}', self.pub, self.ctx)["signed_zero_price"])

    def test_wrong_key(self):
        self.assertFalse(inspect(self.offer, bytes(32), self.ctx)["signed_zero_price"])

    def test_altered_expiry(self):
        record = json.loads(self.offer)
        record["status_read"]["expires_at"] += 100
        doc = json.dumps(record).encode()
        self.assertEqual(inspect(doc, self.pub, self.ctx)["reason"], "bad_signature")

    def test_distinct_price(self):
        record = json.loads(self.offer)
        record["status_read"]["fee_atomic"] = "20000"
        body = signing_bytes(record["status_read"], scope(**self.ctx))
        record["signature"] = self.key.sign(body).hex()
        doc = json.dumps(record).encode()
        self.assertEqual(inspect(doc, self.pub, self.ctx)["reason"], "priced_read")

    def test_rollback_during_write(self):
        self.clock.side_effect = [T+56, T+55]
        with self.assertRaises(Hold):
            self.run_read()
        self.clock.side_effect = None
        self.empty()

    def test_expiry_before_commit(self):
        self.clock.side_effect = [T+59, T+60]
        with self.assertRaises(Hold):
            self.run_read()
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT COUNT(body) FROM free_view").fetchone()[0], 0)
        db.close()

    def test_expiry_after_commit(self):
        self.clock.side_effect = [T+59, T+59, T+60]
        with self.assertRaises(Hold):
            self.run_read()
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT COUNT(body) FROM free_view").fetchone()[0], 1)
        db.close()
        self.clock.side_effect = None
        self.clock.return_value = T+60
        with self.assertRaises(Hold):
            self.run_read(cached_only=True)

    def test_clock_before_retained_snapshot(self):
        self.run_read()
        self.clock.return_value = T+53
        with self.assertRaises(Hold):
            self.run_read()

    def test_changed_file(self):
        other = self.path.parent / "other.db"
        FirstStatus.create(other)
        with self.assertRaises(Hold):
            read(FirstStatus(other, self.pin), self.ctx)

    def test_no_replacement_on_lost_database(self):
        path = self.path.parent / "missing.db"
        with self.assertRaises(Hold):
            read(FirstStatus(path, self.pin), self.ctx)
        self.assertFalse(path.exists())

    def test_corrupt_snapshot(self):
        self.run_read()
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE free_view SET body=?", (b"{}",))
        db.close()
        with self.assertRaises(Hold):
            self.run_read()

    def test_frozen_when_job_moves_forward(self):
        args = (ACCOUNT, self.ctx["operation"], REQUEST)
        task = self.store.start(*args)
        body, _ = self.run_read()
        self.store.finish(*args, task, b"done")
        self.assertEqual(self.store.lookup(*args)["state"], "stored")
        self.assertEqual(json.loads(body)["snapshot"]["state"], "started_outcome_unknown")
        self.assertEqual(self.run_read(cached_only=True), (body, False))

    def test_stored_result_never_includes_payload(self):
        prepare(self.store, 1, self.key)
        data, _ = read(self.store, context(1))
        self.assertEqual(json.loads(data)["snapshot"]["state"], "stored")
        self.assertNotIn(b"synthetic result", data)
        self.assertNotIn(ACCOUNT, data)
        self.assertNotIn(context(1)["operation"], data)

    def test_no_shared_reference_to_another_order(self):
        prepare(self.store, 1, self.key)
        first, _ = self.run_read()
        second, _ = read(self.store, context(1))
        self.assertNotEqual(json.loads(first)["binding_sha256"], json.loads(second)["binding_sha256"])
        self.assertEqual(self.run_read(), (first, False))


if __name__ == "__main__":
    unittest.main()
