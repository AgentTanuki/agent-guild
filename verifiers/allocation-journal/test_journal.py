"""Synthetic payments. No network, real assets or secrets."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from example import context, demo, j, public, sign, split, Ed25519PrivateKey


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.d = TemporaryDirectory()
        self.addCleanup(self.d.cleanup)
        self.path = Path(self.d.name).resolve() / "observations.sqlite"
        self.id = j.provision(self.path)
        self.t, self.a, self.b = context()
        self.terms = j.wire(self.t)
        self.event = j.wire(self.t["event"])
        self.full = sign(self.t, self.a, 50)
        self.partial = sign(self.t, self.b, 20)

    def held(self, result, reason=None):
        self.assertEqual(result["decision"], "hold")
        self.assertEqual(result["authorized_actions"], [])
        self.assertIsNone(result["credit_units"])
        self.assertEqual(result["network_requests"], 0)
        self.assertIs(result["signer_authority_verified"], False)
        self.assertIs(result["settlement_verified"], False)
        self.assertIs(result["bookable"], False)
        if reason:
            self.assertEqual(result["reason"], reason)
        return result

    def seen(self, value, reason, terms=None):
        return self.held(j.observe(self.path, self.id, terms or self.terms, value), reason)

    def view(self, reason, event=None):
        return self.held(j.status(self.path, self.id, event or self.event), reason)

    def test_example(self):
        doc = demo()
        self.assertEqual(doc["naive_combined_units"] - doc["payment_units"], 30)
        self.assertEqual(doc["shared_journal"], "conflict")
        self.assertEqual(doc["first_observations"], 1)

    def test_all_31_by_31(self):
        pairs = [(a, sign(self.t, self.a, a), sign(self.t, self.b, a)) for a in range(20, 51)]
        counts = Counter()
        for review, payer, _ in pairs:
            self.held(j.inspect(self.terms, payer), "signature_matches")
            for other, _, agent in pairs:
                delta = review + (50-other) - 50
                expected = "conflict" if delta else "one_allocation_in_sample"
                r = self.held(j.compare(self.terms, [payer, agent]), expected)
                self.assertEqual(r["allocations"], 1 + int(delta != 0))
                counts[(delta > 0) - (delta < 0)] += 1
        self.assertEqual(counts, {1: 465, -1: 465, 0: 31})

    def test_same_claim_repeat(self):
        self.view("unseen")
        self.seen(self.full, "first_observation")
        self.seen(self.full, "repeat_observation")
        proof = sign(self.t, self.b, 50)
        self.assertNotEqual(proof, self.full)
        self.seen(proof, "repeat_observation")
        r = self.view("one_allocation_observed")
        self.assertEqual(r["allocation"], j.inspect(self.terms, proof)["allocation"])

    def test_conflict_is_sticky(self):
        self.seen(self.partial, "first_observation")
        for item in [self.full, self.partial, sign(self.t, self.a, 32), self.full]:
            self.seen(item, "conflict")
            self.assertNotIn("allocation", self.view("conflict"))
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute("SELECT * FROM evidence").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertNotEqual(rows[0][1], rows[0][2])
        self.assertTrue(all(len(x) == 64 for x in rows[0]))

    def test_previously_agreed_custodian_only(self):
        changed = dict(self.t, custodian=None)
        self.seen(self.partial, "invalid_packet", j.wire(changed))
        other = Ed25519PrivateKey.generate()
        guess = dict(self.t, custodian=public(other))
        self.seen(sign(guess, other, 30), "invalid_packet")
        self.view("unseen")
        self.seen(sign(changed, self.a, 30), "first_observation", j.wire(changed))

    def test_invalid_signature_and_signer_substitution(self):
        m = json.loads(self.full)
        m["signature"] = "f"*128
        self.seen(j.wire(m), "invalid_packet")
        m = json.loads(self.full)
        m["statement"]["signer"] = public(self.b)
        self.seen(j.wire(m), "invalid_packet")
        m = json.loads(self.full)
        m["statement"]["claim"]["allocation"] = split(30)
        self.seen(j.wire(m), "invalid_packet")
        self.view("unseen")

    def test_forged_or_unbalanced_partitions(self):
        for parts in [split(19), split(51), split(30)[::-1], split(30)[:1],
                      [split(30)[0], split(30)[0]], [],
                      [split(30)[0], dict(split(30)[1], units="19")],
                      [split(30)[0], dict(split(30)[1], units="21")],
                      [split(30)[0], dict(split(30)[1], job="f"*64)]]:
            with self.assertRaises(ValueError):
                j.signing_bytes(self.terms, j.wire(parts), public(self.a))
            m = json.loads(self.full)["statement"]
            m["claim"]["allocation"] = parts
            # Even a mathematically valid signature from an allowed key
            # cannot make an invalid allocation count as a partition.
            s = self.a.sign(j.wire(m)).hex()
            self.seen(j.wire(dict(statement=m, signature=s)), "invalid_packet")
        self.view("unseen")

    def test_integer_and_field_validation(self):
        for v in [True, 50, 50.0, "50.0", "0050", " 50", "+50", "-0", "50\n", "5e1",
                  None, "0", str(2**256), {}, [], "\uff15\uff10"]:
            self.seen(self.full, "invalid_packet", j.wire(dict(self.t, total=v)))
        for n in [None, -1, 2**32, "0", False, 0.0]:
            event = dict(self.t["event"], position=n)
            self.view("invalid_event", j.wire(event))
        for terms in [dict(self.t, payer="0"*64), dict(self.t, jobs=self.t["jobs"]*2),
                      dict(self.t, jobs=[]), dict(self.t, jobs=self.t["jobs"]*65),
                      dict(self.t, memo="extra"), dict(self.t, custodian=self.t["payer"])]:
            self.seen(self.full, "invalid_packet", j.wire(terms))
        self.view("unseen")

    def test_upper_bound_and_zero(self):
        m = dict(self.t, total=str(2**256-1), jobs=[dict(job="a"*64, cap=str(2**256-1))])
        data = j.wire(m)
        parts = j.wire([dict(job="a"*64, units=m["total"])])
        raw = j.signing_bytes(data, parts, public(self.a))
        packet = j.wire(dict(statement=json.loads(raw), signature=self.a.sign(raw).hex()))
        self.seen(packet, "first_observation", data)
        self.seen(self.full, "conflict")

    def test_prior_event_binding(self):
        for k, v in [("asset", "8"*64), ("recipient", "7"*64), ("terms", "8"*64),
                     ("total", "45"), ("payer", public(self.b)),
                     ("event", dict(self.t["event"], position=1)),
                     ("event", dict(self.t["event"], ledger="7"*64)),
                     ("event", dict(self.t["event"], transaction="7"*64))]:
            self.seen(self.full, "invalid_packet", j.wire(dict(self.t, **{k: v})))
        self.view("unseen")
        self.seen(self.full, "first_observation")
        new = dict(self.t, event=dict(self.t["event"], position=1))
        self.seen(sign(new, self.b, 22), "first_observation", j.wire(new))
        self.view("one_allocation_observed")
        self.view("one_allocation_observed", j.wire(new["event"]))

    def test_relabelled_scope_keeps_the_event(self):
        self.seen(self.full, "first_observation")
        newer = deepcopy(self.t)
        newer["terms"] = "d"*64
        newer["jobs"][1]["cap"] = "40"
        self.seen(sign(newer, self.a, 50), "conflict", j.wire(newer))
        self.view("conflict")

    def test_wire(self):
        for raw in [None, "", b"", b"\x80", b"1e10000", b"NaN", b"\n"+self.full, self.full+b" ",
                    self.full+self.full, b'{"x":1,"x":2}', b"["*9000+b"]"*9000, b"x"*65537,
                    self.full.replace(b'{"signature":', b'{"signature":"","signature":')]:
            self.seen(raw, "invalid_packet")
        self.view("unseen")
        self.held(j.compare(self.terms, [self.full]*257), "invalid_packet")
        self.held(j.compare(self.terms, []), "invalid_packet")

    def test_synthetic_wire_vector(self):
        data = json.loads((HERE / "fixture.json").read_bytes())
        self.assertIs(data["synthetic"], True)
        ts = j.wire(data["terms"])
        self.assertEqual(data["order"], [0, 1, 2, 0])
        self.assertEqual(data["expected"], ["first_observation", "repeat_observation",
                                            "conflict", "conflict"])
        distinct = set()
        for i, expect in zip(data["order"], data["expected"]):
            raw = j.wire(data["packets"][i])
            self.seen(raw, expect, ts)
            item = self.held(j.inspect(ts, raw), "signature_matches")
            distinct.add(item["allocation"])
            self.assertEqual(item["event"], "a02f13afcb694842695258c9880510fc951a79e0938d172f37c4f5c55017ede7")
        self.assertEqual(len(distinct), 2)


    def test_job_boundary(self):
        for count in [128, 129]:
            jobs = [dict(job=f"{i+1:064x}", cap="1") for i in range(count)]
            parts = [dict(job=row["job"], units=str(int(i < 50))) for i, row in enumerate(jobs)]
            terms = j.wire(dict(self.t, jobs=jobs))
            if count == 129:
                with self.assertRaises(ValueError):
                    j.signing_bytes(terms, j.wire(parts), public(self.a))
            else:
                message = j.signing_bytes(terms, j.wire(parts), public(self.a))
                packet = j.wire(dict(statement=json.loads(message), signature=self.a.sign(message).hex()))
                self.seen(packet, "first_observation", terms)

    def test_requires_preexisting_trusted_journal(self):
        with self.assertRaises(FileExistsError):
            j.provision(self.path)
        other = self.path.with_name("new")
        wrong = j.provision(other)
        alias = self.path.with_name("alias")
        alias.symlink_to(self.path)
        missing = self.path.with_name("missing")
        broken = self.path.with_name("broken")
        broken.write_bytes(b"invalid journal")
        for path, identity in [(self.path, wrong), (other, self.id), (missing, self.id),
                               (alias, self.id), (self.path.parent, self.id), (self.path, None),
                               (self.path, "0"*64), (broken, self.id)]:
            self.held(j.observe(path, identity, self.terms, self.full), "journal_unavailable")
            self.held(j.status(path, identity, self.event), "journal_unavailable")
        self.assertFalse(missing.exists())
        self.view("unseen")
        self.held(j.status(other, wrong, self.event), "unseen")

    def test_inconsistent_rows_fail_closed(self):
        self.seen(self.full, "first_observation")
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("UPDATE evidence SET first_digest=?", ("0000",))
            db.commit()
        self.view("journal_unavailable")
        self.seen(self.partial, "journal_unavailable")

    def test_separate_views(self):
        other = self.path.with_name("other")
        identity = j.provision(other)
        self.seen(self.full, "first_observation")
        self.held(j.observe(other, identity, self.terms, self.partial), "first_observation")
        a = self.view("one_allocation_observed")
        b = self.held(j.status(other, identity, self.event), "one_allocation_observed")
        self.assertEqual(a["event"], b["event"])
        self.assertNotEqual(a["allocation"], b["allocation"])
        self.assertNotEqual(a["journal"], b["journal"])
        self.seen(self.partial, "conflict")
        self.held(j.status(other, identity, self.event), "one_allocation_observed")

    def test_invalid_does_not_shadow_conflict(self):
        self.seen(self.full, "first_observation")
        self.seen(self.partial + b"x", "invalid_packet")
        self.view("one_allocation_observed")
        self.seen(self.partial, "conflict")
        self.seen(b"{}", "invalid_packet")
        self.view("conflict")

    def worker(self, action, packets, rc=0):
        program = """
import json, os, sqlite3, sys
sys.path.insert(0, sys.argv[1])
from example import j
path, identity, terms, items = json.load(sys.stdin)
t = terms.encode()
items = [p.encode() for p in items]
""" + action
        data = json.dumps([str(self.path), self.id, self.terms.decode(), [p.decode() for p in packets]])
        p = subprocess.run([sys.executable, "-IB", "-c", program, str(HERE)], text=True,
                           input=data, capture_output=True, timeout=40)
        self.assertEqual(p.returncode, rc, p.stderr)
        return json.loads(p.stdout) if rc == 0 else None

    def test_interrupted_writer_and_reply_loss(self):
        self.worker("""
r = j.inspect(t, items[0])
db = sqlite3.connect(path)
db.execute("BEGIN IMMEDIATE")
db.execute("INSERT INTO evidence VALUES (?, ?, NULL)", (r["event"], r["allocation"]))
os._exit(17)
""", [self.full], 17)
        self.view("unseen")
        self.worker("""
r = j.observe(path, identity, t, items[0])
os._exit(18 if r["reason"] == "first_observation" else 19)
""", [self.full], 18)
        self.seen(self.full, "repeat_observation")
        self.seen(self.partial, "conflict")
        self.view("conflict")

    def test_eight_processes(self):
        def send(i):
            return self.worker("""
print(json.dumps([j.observe(path, identity, t, x) for x in items]))
""", [self.full if i % 2 == 0 else self.partial]*8)
        with ThreadPoolExecutor(max_workers=8) as pool:
            reasons = Counter(self.held(r)["reason"] for batch in pool.map(send, range(8)) for r in batch)
        self.assertEqual(sum(reasons.values()), 64)
        self.assertEqual(reasons["first_observation"], 1)
        self.assertGreaterEqual(reasons["conflict"], 32)
        self.assertLessEqual(reasons["repeat_observation"], 31)
        self.assertFalse(reasons.keys() - {"first_observation", "repeat_observation", "conflict"})
        self.view("conflict")
        self.seen(self.full, "conflict")


if __name__ == "__main__":
    unittest.main()
