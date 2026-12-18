"""Offline tests, including 128 batches, witnesses across boundaries, and input holds."""
from hashlib import sha256
import json
from pathlib import Path
from shutil import copyfile
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import offline  # noqa: E402
import align  # noqa: E402

RAW = (ROOT / "example.json").read_bytes()
PIN = "cb396aac7cf5ecacdaa6ef6ffcb7bd5486148d7b46f7a1090964847cb1c4774b"


def wire(d):
    return json.dumps(d, separators=(",", ":")).encode()


def large(n=128, count=32):
    """Every transfer is distinct except the first, also referenced by the last row."""
    template = json.loads(RAW)["trusted"][0]["transfer"]["1"]
    docs = {"batches": [], "trusted": []}
    for j in range(1, n+1):
        source = f"{50000+j:032x}"
        batch = {"source": source, "attempts": []}
        book = {"source": source, **{k: {} for k in align.REFS}}
        for label in range(1, count+1):
            k = (j-1)*count + label
            event = 1 if k == n*count else k
            for i, column in enumerate(align.REFS[:3]):
                book[column][str(label)] = f"{i*10000+k:032x}"
            batch["attempts"].append(dict(purchase=label, authorization=label, transfer=label,
                terms=label, delivered=True, settlement="confirmed"))
            book["transfer"][str(label)] = dict(template, transaction=f"0x{20000+event:064x}",
                block_number=100+event, block_hash=f"0x{30000+event:064x}", finalized_through=10000)
        docs["batches"].append(batch)
        docs["trusted"].append(book)
    return docs


def signed_snapshot(d, size=None):
    raw = wire(d)
    return offline.review(raw, sha256(raw).hexdigest(), len(d["batches"]) if size is None else size)


class TestOffline(unittest.TestCase):
    def check_flags(self, result):
        self.assertIs(result["payment_hold"], True)
        self.assertEqual(result["authorized_actions"], [])
        self.assertEqual(result["cost_credits"], 0)
        for field in align.denied():
            self.assertIs(result[field], False)
        self.assertNotIn("payload", result)

    def hold(self, r):
        self.check_flags(r)
        self.assertEqual(r["status"], "hold")
        self.assertEqual(r["decisions"], [])
        self.assertNotIn("0x", str(r))

    def test_readme_and_alias_kit(self):
        self.assertEqual(sha256(RAW).hexdigest(), PIN)
        q = offline.review(RAW, PIN, 2)
        self.check_flags(q)
        self.assertEqual(q["purchases_with_alerts"], 4)
        self.assertEqual([d["purchase"] for d in q["decisions"] if d["alerts"]], [2, 3, 6, 7])
        result = align.review(RAW)
        self.assertEqual([d["purchase"] for d in q["decisions"]],
                         [a["purchase"] for a in result["payload"]["attempts"]])
        for term in ("0x", "eip155:", "finalized_through", "source", "block_hash"):
            self.assertNotIn(term, str(q))

    def test_unknown_pin(self):
        for p in ("", None, 123, PIN.upper(), "0"*64, "abc"):
            self.hold(offline.review(RAW, p, 2))
        self.hold(offline.review(RAW.rstrip(), PIN, 2))

    def test_expectation(self):
        for count in (0, False, 1, True, 3, 129, "2", None):
            self.hold(offline.review(RAW, PIN, count))

    def test_snapshot_changed(self):
        d = json.loads(RAW)
        d["batches"][0]["attempts"][0]["delivered"] = False
        self.hold(offline.review(wire(d), PIN, 2))
        d["batches"].pop()
        d["trusted"].pop()
        self.hold(signed_snapshot(d, 2))

    def test_crosses_32(self):
        d = large(2, 17)
        self.assertEqual(align.review(wire(d))["status"], "hold")
        q = signed_snapshot(d)
        self.check_flags(q)
        self.assertEqual([r["purchase"] for r in q["decisions"] if r["alerts"]], [1, 34])
        for i in (0, 1):
            one = {k: [v[i]] for k, v in d.items()}
            self.assertEqual(signed_snapshot(one)["purchases_with_alerts"], 0)

    def test_first_and_last_of_4096(self):
        q = signed_snapshot(large())
        self.check_flags(q)
        self.assertEqual((q["batches"], q["attempts"], q["purchases"]), (128, 4096, 4096))
        self.assertEqual([r["purchase"] for r in q["decisions"] if r["alerts"]], [1, 4096])
        self.assertEqual(q["decisions"][0]["reused_columns"], ["transfer"])

    def test_too_many_sources_or_rows(self):
        self.hold(signed_snapshot(large(129, 1)))
        self.hold(signed_snapshot(large(2, 33)))
        self.hold(offline.review(b" " * (offline.MAX_BYTES+1), "0"*64, 1))

    def test_conflict_in_last_batch(self):
        d = large(4)
        d["trusted"][-1]["transfer"]["32"]["block_hash"] = "0x" + "a"*64
        self.hold(signed_snapshot(d))

    def test_missing_or_substituted_book(self):
        for k in ("terms", "authorization", "purchase", "transfer"):
            d = large(4)
            del d["trusted"][-1][k]["32"]
            self.hold(signed_snapshot(d))
        d = large(4)
        d["trusted"][-1]["source"] = "f"*32
        self.hold(signed_snapshot(d))

    def test_optional_flags_are_boolean_only(self):
        d = json.loads(RAW)
        row = d["batches"][0]["attempts"][0]
        row.update(original_retained=True, seller_replay_verified=False)
        self.check_flags(signed_snapshot(d))
        out = align.review(wire(d))["payload"]["attempts"][0]
        self.assertTrue(out["original_retained"])
        self.assertFalse(out["seller_replay_verified"])
        for field in ("original_retained", "seller_replay_verified"):
            bad = json.loads(wire(d))
            bad["batches"][0]["attempts"][0][field] = 1
            self.hold(signed_snapshot(bad))

    def test_opaque_relabeling(self):
        d = large(4, 3)
        base = signed_snapshot(d)
        for book in d["trusted"]:
            for key in align.REFS[:3]:
                for label, token in book[key].items():
                    book[key][label] = f"{int(token,16)+777:032x}"
        self.assertEqual(signed_snapshot(d), base)

    def test_cross_slot_term_and_status_change(self):
        d = json.loads(RAW)
        a, b = d["trusted"]
        for field in ("purchase", "authorization", "transfer"):
            b[field]["1"] = a[field]["1"]
        q = signed_snapshot(d)
        self.assertEqual(q["decisions"][0]["alerts"], ["terms_changed"])
        b["terms"]["1"] = a["terms"]["1"]
        for j, batch in enumerate(d["batches"]):
            batch["attempts"][0].update(delivered=False, response_state="accepted_pending",
                job_lookup="client_key", status_fee="may_charge" if j else "verified_free")
        q = signed_snapshot(d)
        self.assertEqual(q["decisions"][0]["status_read"], "hold_may_charge")
        self.assertEqual(q["decisions"][0]["action"], "hold_without_lookup")
        self.check_flags(q)

    def test_component_replaced(self):
        for dependency in ("ALIGN", "ENGINE"):
            with patch.object(offline, dependency, "0"*64):
                self.hold(offline.review(RAW, PIN, 2))

    def test_malformed(self):
        events = [b"", b"{", b"null", b'{"trusted":[],"batches":[],"trusted":[]}', b"\xfe",
                  b"["*2000+b"]"*2000, b'{"batches":[1],"trusted":1e300}']
        for raw in events:
            self.hold(offline.review(raw, sha256(raw).hexdigest(), 1))

    def test_cli(self):
        args = ["--sha256", PIN, "--expected-batches", "2"]
        for flags, code in ((args, 0), ([], 2), (args[:-1]+["-1"], 2), (args+["extra"], 2)):
            r = subprocess.run([sys.executable, "-IB", str(ROOT/"offline.py"), *flags],
                               input=RAW, capture_output=True, timeout=10)
            self.assertFalse(r.stderr)
            self.assertEqual(r.returncode, code)
            if code:
                self.hold(json.loads(r.stdout))
            else:
                self.assertEqual(json.loads(r.stdout), offline.review(RAW, PIN, 2))

    def test_no_companion(self):
        with tempfile.TemporaryDirectory() as tmp:
            program = Path(tmp) / "offline.py"
            copyfile(ROOT / "offline.py", program)
            r = subprocess.run([sys.executable, "-IB", str(program), "--sha256", PIN,
                                "--expected-batches", "2"], input=RAW, capture_output=True, timeout=10)
            self.assertFalse(r.stderr)
            self.assertEqual(r.returncode, 2)
            self.hold(json.loads(r.stdout))


if __name__ == "__main__":
    unittest.main()
