"""Control cases and adversarial *synthetic* reads for the local example."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import itertools
import importlib.util
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("demo", HERE / "demo.py")
demo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(demo)
o, Hold, Router = demo.orders, demo.Hold, demo.Router
P, K, T = demo.ARGS
A, E, F = demo.AUTH, demo.EVENT, demo.FILE


class TestOrders(unittest.TestCase):
    def setUp(self):
        d = TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = Path(d.name) / "router.sqlite"
        self.identity = Router.create(self.path)
        self.r = Router(self.path, self.identity)
        self.card = self.r.reserve(P, K, T)
        self.ref = self.card["order_reference"]
        self.args = P, K, T, self.card

    def read(self, prior=None):
        return o.recover(self.r, *self.args, read_challenge=o.challenge(), prior=prior)

    def record(self):
        ticket = self.r.claim(*self.args)
        self.r.record_authorization(*self.args, ticket, A)
        return ticket

    def admit(self):
        self.record()
        return self.r.admit_verified(*self.args, A, verified_event=E)

    def finish(self):
        self.admit()
        worker = self.r.start(*self.args)
        self.r.finish(*self.args, worker, F)
        return worker

    def test_reference_before_any_authorization(self):
        self.assertEqual(self.r.reserve(P, K, T), self.card)
        self.assertEqual(self.read()["phase"], "reserved")
        self.assertEqual(len(self.ref), 36)
        self.assertEqual(set(self.card), {"format", "issuer", "order_reference", "binding"})

    def test_recover_reservation_read_only_after_timeout(self):
        before = self.path.read_bytes()
        self.assertEqual(self.r.find(P, K, T), self.card)
        self.assertEqual(self.r.find(P, K, T), Router(self.path, self.identity).find(P, K, T))
        for values in ((b"other", K, T), (P, b"other", T), (P, K, T+b"changed")):
            self.assertRaises(Hold, self.r.find, *values)
        self.assertEqual(before, self.path.read_bytes())
        self.assertEqual(self.read()["phase"], "reserved")

    def test_issuer_scoped_id(self):
        p = self.path.with_name("other.sqlite")
        alt = Router(p, Router.create(p))
        self.assertNotEqual(alt.issuer, self.r.issuer)
        self.assertRaises(Hold, alt.claim, *self.args)
        self.assertRaises(Hold, alt.status, P, self.ref, o.challenge())

    def test_empty_inputs_do_not_create_claims(self):
        for field in range(3):
            for bad in (b"", None, True, 42, "x", bytearray(b"a"), b"t"*1048577):
                args = [P, K, T]
                args[field] = bad
                self.assertRaises(Hold, self.r.reserve, *args)
        self.assertEqual(self.read()["revision"], 0)

    def test_request_mismatch_does_not_replace_first(self):
        self.assertRaises(Hold, self.r.reserve, P, K, T+b" ")
        self.assertRaises(Hold, self.r.claim, P, K, T+b" ", self.card)
        self.assertEqual(self.r.reserve(P, K, T), self.card)
        self.assertEqual(len(self.r.claim(*self.args)), 32)

    def test_same_body_two_keys(self):
        other = self.r.reserve(P, b"key-2", T)
        self.assertNotEqual(other["order_reference"], self.ref)
        self.assertNotEqual(other["binding"], self.card["binding"])
        self.assertRaises(Hold, self.r.claim, P, K, T, other)

    def test_caller_isolation_and_absence(self):
        p = b"another"
        other = self.r.reserve(p, K, T)
        self.finish()
        for principal, reference in ((p, self.ref), (P, other["order_reference"]), (P, "ord_"+"a"*32)):
            with self.assertRaises(Hold) as caught:
                self.r.status(principal, reference, o.challenge())
            self.assertEqual(str(caught.exception), "missing, mismatched or inconsistent order evidence")
        self.assertRaises(Hold, self.r.original, p, K, T, self.card)
        self.assertEqual(self.r.original(*self.args), F)

    def test_fabricated_reference_and_binding(self):
        value = o._receipt(self.r.issuer, "ord_"+"b"*32, o._hash(P), o._hash(K), o._hash(T))
        # Locally consistent values are insufficient to write to the real journal.
        o.pin(value, issuer=self.r.issuer, principal=P, key=K, terms=T)
        self.assertRaises(Hold, self.r.claim, P, K, T, value)
        self.assertEqual(len(self.r.claim(*self.args)), 32)

    def test_missing_replaced_or_recreated_store(self):
        identity = self.identity
        self.assertRaises(FileExistsError, Router.create, self.path)
        self.path.rename(self.path.with_suffix(".retained"))
        stale = Router(self.path, identity)
        self.assertRaises(Hold, stale.reserve, P, K, T)
        self.assertFalse(self.path.exists())
        Router.create(self.path)
        self.assertRaises(Hold, stale.status, P, self.ref, o.challenge())
        self.assertRaises(Hold, stale.reserve, P, K, T)

    def test_payment_outcome_unknown_survives_reopen(self):
        self.r.claim(*self.args)
        self.r = Router(self.path, self.identity)
        self.assertEqual(self.read()["phase"], "claim_outcome_unknown")
        self.assertRaises(Hold, self.r.claim, *self.args)
        self.assertRaises(Hold, self.r.admit_verified, *self.args, A, verified_event=E)

    def test_cannot_skip_preparation_or_proof(self):
        self.assertRaises(Hold, self.r.record_authorization, *self.args, bytes(32), A)
        self.assertRaises(Hold, self.r.admit_verified, *self.args, A, verified_event=E)
        self.record()
        self.assertRaises(Hold, self.r.start, *self.args)
        self.assertRaises(Hold, self.r.original, *self.args)
        self.assertRaises(Hold, self.r.admit_verified, *self.args, A, verified_event=None)
        self.assertEqual(self.read()["phase"], "authorization_recorded")

    def test_reject_changed_or_malformed_authorization(self):
        ticket = self.record()
        self.r.record_authorization(*self.args, ticket, A)
        for value in (None, (), A[:3], (True, *A[1:]), (-1, *A[1:]), (2**256, *A[1:]),
                      (8453, b"bad", *A[2:]), (8453, A[1], b"bad", A[3]),
                      (*A[:3], b"bad"), (*A[:3], b"n"*32), (1, *A[1:])):
            self.assertRaises(Hold, self.r.record_authorization, *self.args, ticket, value)
            self.assertRaises(Hold, self.r.admit_verified, *self.args, value, verified_event=E)
        self.assertRaises(Hold, self.r.record_authorization, *self.args, b"x"*32, A)
        self.r.admit_verified(*self.args, A, verified_event=E)

    def test_authorization_bound_once(self):
        self.record()
        for p, k in ((P, b"k2"), (b"next", K)):
            args = p, k, T, self.r.reserve(p, k, T)
            ticket = self.r.claim(*args)
            self.assertRaises(Hold, self.r.record_authorization, *args, ticket, A)
            self.assertEqual(self.r.status(p, args[3]["order_reference"], o.challenge())["revision"], 1)
        self.r.admit_verified(*self.args, A, verified_event=E)

    def test_event_bound_once_but_another_log_is_distinct(self):
        self.admit()
        args = P, b"new-key", T, self.r.reserve(P, b"new-key", T)
        new = (*A[:3], b"2"*32)
        self.r.record_authorization(*args, self.r.claim(*args), new)
        self.assertRaises(Hold, self.r.admit_verified, *args, new, verified_event=E)
        self.assertRaises(Hold, self.r.start, *args)
        self.r.admit_verified(*args, new, verified_event=(E[0], E[1], E[2]+1))
        self.r.start(*args)
        self.assertEqual(self.read()["phase"], "admitted")

    def test_event_changed_does_not_replace_job(self):
        admission = self.admit()
        self.assertEqual(admission, self.r.admit_verified(*self.args, A, verified_event=E))
        for wrong in ((1, E[1], E[2]), (8453, E[1], True), (8453, E[1], 3), (8453, b"x", 2)):
            self.assertRaises(Hold, self.r.admit_verified, *self.args, A, verified_event=wrong)
        self.assertEqual(self.read()["revision"], 3)

    def test_missing_or_duplicate_worker(self):
        self.admit()
        ticket = self.r.start(*self.args)
        self.r = Router(self.path, self.identity)
        self.assertRaises(Hold, self.r.start, *self.args)
        self.assertRaises(Hold, self.r.finish, *self.args, b"bad", F)
        self.assertEqual(self.read()["phase"], "work_outcome_unknown")
        self.r.finish(*self.args, ticket, F)
        self.assertEqual(self.r.original(*self.args), F)

    def test_immutable_result_and_no_read_side_effects(self):
        owner = self.finish()
        self.r.finish(*self.args, owner, F)
        self.assertRaises(Hold, self.r.finish, *self.args, owner, F+b"!")
        pristine = self.path.read_bytes()
        self.assertEqual(demo.race(lambda: self.r.original(*self.args)), [F]*8)
        self.assertEqual(self.read()["result_sha256"], sha256(F).hexdigest())
        self.assertEqual(self.path.read_bytes(), pristine)

    def test_storage_corruption_does_not_recover_altered_bytes(self):
        self.finish()
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE jobs SET result=?", (F+b"x",))
        db.close()
        self.assertRaises(Hold, self.r.original, *self.args)
        self.assertRaises(Hold, self.read)

    def test_wrong_job_binding_held(self):
        self.finish()
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE jobs SET binding=?", (bytes(32),))
        db.close()
        self.assertRaises(Hold, self.read)

    def test_status_rejects_wrong_substitution(self):
        row = self.read()
        nonce = row["challenge"]
        for key, value in (("issuer", "3"*64), ("format", "other"), ("order_reference", "ord_"+"f"*32),
                           ("binding", "4"*64), ("challenge", "5"*32), ("revision", False),
                           ("revision", -1), ("phase", "result_stored"), ("result_sha256", "6"*64),
                           ("extra", 0)):
            self.assertRaises(Hold, o.check_read, self.card, dict(row, **{key: value}), read_challenge=nonce)
        for key in row:
            del_one = {k: v for k, v in row.items() if k != key}
            self.assertRaises(Hold, o.check_read, self.card, del_one, read_challenge=nonce)
        self.assertEqual(row, o.check_read(self.card, row, read_challenge=nonce))

    def test_stale_or_rollback_status(self):
        old = self.read()
        self.finish()
        now = self.read(old)
        self.assertRaises(Hold, o.check_read, self.card, old, read_challenge=old["challenge"], prior=now)
        self.assertRaises(Hold, o.check_read, self.card, now, read_challenge=now["challenge"], prior=now)
        self.assertRaises(Hold, o.check_read, self.card, now, read_challenge=old["challenge"])
        later = self.read(now)
        self.assertRaises(Hold, o.check_read, self.card, dict(later, result_sha256="b"*64),
                          read_challenge=later["challenge"], prior=now)
        self.assertEqual(self.read(later)["revision"], 5)

    def test_no_echo_of_buyer_secrets(self):
        self.finish()
        row = self.read()
        data = json.dumps(row).encode("ascii")
        for x in (P, K, T, F, A[1], A[2], A[3], E[1], b"ticket", b"credential", b"nonce"):
            self.assertNotIn(x, data)
        self.assertEqual(set(row)-set(self.card), {"challenge", "revision", "phase", "result_sha256"})

    def test_permutations_of_evidence_are_distinct(self):
        states = set()
        for agreement, inclusion, entitlement in itertools.product(
                (None, F, F+b"X"), ("unknown", "confirmed", "absent_in_checked_range"),
                ("unknown", "granted", "denied")):
            v = o.review(candidate=agreement, expected_file_sha256=sha256(F).hexdigest(),
                         inclusion=inclusion, entitlement=entitlement)
            states.add((v["file_agreement"], v["inclusion"], v["order_entitlement"]))
            self.assertEqual(v["authorized_actions"], [])
            self.assertTrue(v["payment_hold"])
        self.assertEqual(len(states), 27)

    def test_nothing_derived_from_a_status_label_or_hash(self):
        self.finish()
        state = self.read()
        self.assertRaises(Hold, o.review, inclusion=state["phase"])
        self.assertRaises(Hold, o.review, entitlement=state["result_sha256"])
        self.assertEqual(o.review(candidate=F)["file_agreement"], "unknown")
        self.assertEqual(o.review(inclusion="confirmed")["order_entitlement"], "unknown")
        self.assertEqual(o.review()["authorized_actions"], [])

    def test_two_requests_race(self):
        def choose(terms):
            try:
                return self.r.reserve(P, b"fresh", terms)
            except Hold:
                return None
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(choose, [T, T+b"x"]*4))
        self.assertIn([bool(x) for x in results], [[True, False]*4, [False, True]*4])
        self.assertEqual(len({x["order_reference"] for x in results if x}), 1)

    def http(self, ref=None, principal=P, body=None, **changes):
        from io import BytesIO
        nonce = o.challenge()
        if body is None:
            body = o.query(ref or self.ref, nonce)
        env = {"ag.verified_principal": principal, "PATH_INFO": "/order-status",
               "REQUEST_METHOD": "POST", "CONTENT_LENGTH": str(len(body)),
               "CONTENT_TYPE": "application/json", "wsgi.input": BytesIO(body)}
        env.update(changes)
        calls = []
        out = b"".join(o.status_app(self.r)(env, lambda code, headers: calls.append((code, dict(headers)))))
        self.assertEqual(len(calls), 1)
        code, headers = calls[0]
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(int(headers["Content-Length"]), len(out))
        self.assertEqual(set(headers), {"Cache-Control", "Content-Length", "Content-Type"})
        self.assertNotEqual(code[:3], "402")
        if code != "200 OK":
            self.assertEqual(out, b'{"status":"unknown"}')
        return int(code[:3]), out, nonce

    def test_free_wire_read(self):
        self.finish()
        data = self.path.read_bytes()
        code, raw, nonce = self.http()
        self.assertEqual(code, 200)
        d = o.read_status(raw, self.card, read_challenge=nonce)
        self.assertEqual(d["order_reference"], self.ref)
        self.assertEqual(d["phase"], "result_stored")
        self.assertNotIn(F, raw)
        self.assertEqual(data, self.path.read_bytes())

    def test_no_header_auth_or_cross_tenant(self):
        self.assertEqual(self.http(principal=None, HTTP_AG_VERIFIED_PRINCIPAL=P)[0], 403)
        self.assertEqual(self.http(principal="buyer")[0], 403)
        self.assertEqual(self.http(principal=b"other")[0], 503)
        self.assertEqual(self.http(ref="ord_"+"0"*32)[0], 503)
        self.assertEqual(self.http()[0], 200)

    def test_payment_headers_refused_before_reading(self):
        def fail(_):
            self.fail("read before header screening")
        for h in ("HTTP_PAYMENT_SIGNATURE", "HTTP_X_PAYMENT", "HTTP_PAYMENT",
                  "HTTP_X_PAYMENT_SIGNATURE", "HTTP_TRANSFER_ENCODING", "HTTP_CONTENT_ENCODING"):
            self.assertEqual(self.http(**{h: "untrusted", "wsgi.input": type("Fail", (), {"read": fail})})[0], 400)
        self.assertEqual(self.read()["revision"], 0)

    def test_reject_unexpected_paths_and_lengths(self):
        for k, v in (("QUERY_STRING", "order_reference=x"), ("PATH_INFO", "/orders"), ("REQUEST_METHOD", "GET"),
                     ("CONTENT_LENGTH", "050"), ("CONTENT_LENGTH", "257"), ("CONTENT_LENGTH", "-1"),
                     ("CONTENT_LENGTH", "224"), ("CONTENT_LENGTH", "11"), ("CONTENT_TYPE", "text/plain")):
            self.assertIn(self.http(**{k: v})[0], (400, 404))
        self.assertEqual(self.http()[0], 200)

    def test_reject_bad_wire_inputs(self):
        body = o.query(self.ref, o.challenge())
        for raw in (b"", b"null", b"[]", b"{", b"{}", body[:-1] + b',"id":null}',
                    body[:-1]+b',"challenge":"' + b"x"*32 + b'"}',
                    body.replace(b"ord_", b"raw_"), b"\xff", body*4):
            self.assertEqual(self.http(body=raw)[0], 400)
        self.assertEqual(self.http()[0], 200)

    def test_refuse_body_substitution_preserve_pin(self):
        code, raw, nonce = self.http()
        self.assertEqual(code, 200)
        for corrupt in (b"null", b"\xff", raw*8, raw[:-1] + b',"revision":0}', b'{"status":"unknown"}'):
            self.assertRaises(Hold, o.read_status, corrupt, self.card, read_challenge=nonce)
        self.assertEqual(o.read_status(raw, self.card, read_challenge=nonce)["phase"], "reserved")

    def test_hold_if_status_response_times_out(self):
        self.record()
        self.http()
        self.assertRaises(Hold, self.r.claim, *self.args)
        self.assertEqual(demo.ask(self.r, self.card)["phase"], "authorization_recorded")

    def test_shared_example(self):
        raw = (HERE / "timeout.json").read_bytes()
        self.assertEqual(sha256(raw).hexdigest(), "718fbfb1b5df903df74253dbed2dad4cc7e3629cb62ba582c094d9e1bdd93d42")
        q = json.loads(raw)
        fields = {k: v.encode("utf-8") for k, v in q["fields_utf8"].items()}
        card = o.pin(q["initial"], issuer="01"*32, **fields)
        salt = "03"*16
        self.assertEqual(json.loads(o.query(card["order_reference"], salt)), q["status_read"]["body"])
        checked = o.read_status(json.dumps(q["reply"]).encode(), card, read_challenge=salt)
        self.assertEqual((checked["phase"], checked["revision"]), ("authorization_recorded", 2))
        self.assertEqual(o.review(**q["local_observation"]), q["expected"])
        for k in fields:
            self.assertRaises(Hold, o.pin, card, issuer="01"*32, **dict(fields, **{k: fields[k]+b"!"}))

    def test_complete_thread_race(self):
        value = demo.run()
        self.assertEqual(value["single_claims"], 1)
        self.assertEqual(value["work_claims"], 1)
        self.assertEqual(value["reads"], 8)
        self.assertEqual(value["reference_echoes"], 6)
        self.assertEqual(value["payments_sent"], 0)
        self.assertEqual(value["later_synthetic_delivery"]["order_entitlement"], "unknown")


if __name__ == "__main__":
    unittest.main()
