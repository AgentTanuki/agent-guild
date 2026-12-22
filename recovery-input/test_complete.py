"""Run with python3 -IB test_complete.py in a local copy of this directory."""
import hashlib
import itertools
import json
from pathlib import Path
import subprocess
import sys
import unittest


HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from complete import complete, for_worker


def load(name):
    return json.loads((HERE / name).read_bytes())


def encode(data):
    return json.dumps(data, separators=(",", ":")).encode()


SMALL = (HERE / "minimal.json").read_bytes()
ROW = json.loads(SMALL)["attempts"][0]


def one(**changes):
    return encode(dict(attempts=[{**ROW, **changes}]))


class TestRecoveryInput(unittest.TestCase):
    def test_examples(self):
        self.assertEqual(complete(SMALL), load("expanded.json"))
        self.assertEqual(for_worker(SMALL), load("worker.json"))
        self.assertEqual(complete(SMALL)["attempts"][0]["status_fee"], "unspecified")
        self.assertEqual(for_worker(SMALL)["attempts"][0]["status_fee"], "unknown")

    def test_no_implicit_positive_evidence(self):
        r = for_worker(SMALL)
        self.assertIs(r["recipient_requires_provenance"], False)
        first = r["attempts"][0]
        self.assertIsNone(first["transfer"])
        for flag in ("delivered", "seller_replay_verified", "original_retained"):
            self.assertIs(first[flag], False)
        self.assertEqual(first["settlement"], "unknown")
        self.assertEqual(first["refund_state"], "unspecified")

    def test_no_invention_of_missing_required_fields(self):
        for missing in ROW:
            r = {k: v for k, v in ROW.items() if k != missing}
            self.assertRaises(ValueError, for_worker, encode(dict(attempts=[r])))

    def test_local_references_and_duplicate_counters(self):
        r = [{**ROW, "purchase": i, "transfer": i} for i in range(1, 33)]
        for rows in (r, [ROW] * 32, r[::-1]):
            body = encode(dict(attempts=rows, recipient_requires_provenance=True))
            result = for_worker(body)
            self.assertIs(result["recipient_requires_provenance"], True)
            self.assertEqual(len(result["attempts"]), 32)
            for src, dst in zip(rows, result["attempts"]):
                self.assertEqual({key: dst[key] for key in src}, src)
            self.assertEqual(for_worker(encode(result)), result)

    def test_keep_disagreement(self):
        for r in (one(settlement="confirmed"), one(transfer=1)):
            observed = json.loads(r)["attempts"][0]
            after = for_worker(r)["attempts"][0]
            self.assertEqual(observed["settlement"], after["settlement"])
            self.assertEqual(observed.get("transfer"), after["transfer"])

    def test_price_never_assumed_free(self):
        prices = ("unspecified", "unknown", "may_charge", "verified_free")
        for price, lookup in itertools.product(prices, ("client_key", "task_id", "inconclusive")):
            body = one(job_lookup=lookup, status_fee=price)
            self.assertEqual(complete(body)["attempts"][0]["status_fee"], price)
            new = for_worker(body)["attempts"][0]
            self.assertEqual(new["status_fee"], "unknown" if price == "unspecified" else price)
            self.assertEqual(new["job_lookup"], lookup)

    def test_reject_malformed_data(self):
        bad = [b"", b"null", b"[]", b"\xff", b" " * 65537, SMALL + SMALL, b"[" * 3000,
               b'{"attempts":[],"attempts":[]}', SMALL.replace(b'"terms"', b'"terms":1, "terms"'),
               encode(dict(attempts=[])), encode(dict(attempts=[ROW] * 33)),
               encode(dict(attempts=[1])), encode(dict(attempts=[ROW], x=1)),
               encode(dict(attempts=[ROW], recipient_requires_provenance=0))]
        for key in ("authorization", "terms", "transfer", "purchase"):
            bad.extend(one(**{key: value}) for value in (0, 33, "1", False, 1.0, {}, float("nan")))
        for key in ("delivered", "original_retained", "seller_replay_verified"):
            bad.extend(one(**{key: value}) for value in (0, 1, None, "false"))
        for key in ("url", "address", "signature", "amount", "job_id", "note", "refund_state",
                    "status_fee", "job_lookup", "settlement", "response_state"):
            bad.append(one(**{key: "private"}))
        for sample in bad:
            self.assertRaises(ValueError, for_worker, sample)

    def test_strict_schema(self):
        spec = load("function.json")
        self.assertIs(spec["strict"], True)
        self.assertEqual(spec["name"], "guild_x402_reconcile")
        schema = spec["parameters"]
        attempt = schema["properties"]["attempts"]["items"]
        for body in (complete(SMALL), for_worker(SMALL)):
            for part, data in ((schema, body), (attempt, body["attempts"][0])):
                self.assertEqual(set(part["properties"]), set(part["required"]))
                self.assertIs(part["additionalProperties"], False)
                self.assertEqual(set(part["required"]), set(data))
                for key, rule in part["properties"].items():
                    self.assertNotIn("default", rule)
                    if "enum" in rule:
                        self.assertIn(data[key], rule["enum"])
        self.assertEqual(len(attempt["required"]), 12)

    def test_cli_no_echo(self):
        for data, code in ((one(url="private"), 2), (SMALL, 0)):
            r = subprocess.run([sys.executable, "-IB", str(HERE / "complete.py")],
                               input=data, capture_output=True, timeout=10)
            self.assertEqual(r.returncode, code)
            self.assertNotIn(b"private", r.stderr + r.stdout)
            if not code:
                self.assertEqual(json.loads(r.stdout), for_worker(data))
            else:
                self.assertEqual(r.stdout, b"")
                self.assertEqual(json.loads(r.stderr), {"error":"invalid_redacted_request"})

    def test_index(self):
        index = load("index.json")
        self.assertFalse(index["network"])
        self.assertFalse(index["authorizes_payment"])
        self.assertFalse(index["authorizes_replay"])
        self.assertEqual(set(index["sha256"]), {"README.md", "complete.py", "function.json",
                         "test_complete.py", "minimal.json", "expanded.json", "worker.json"})
        for name, digest in index["sha256"].items():
            self.assertEqual(hashlib.sha256((HERE / name).read_bytes()).hexdigest(), digest)


if __name__ == "__main__":
    unittest.main()
