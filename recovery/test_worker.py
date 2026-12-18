"""Local subset checks. No downloads or example code executed."""
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import unittest

import verify_worker as worker


def digest(b):
    return hashlib.sha256(b).hexdigest()


class Worker(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = worker.ROOT
        raw = (cls.root / worker.INDEX).read_bytes()
        cls.index = json.loads(raw)
        cls.pin = digest(raw)
        cls.checks = cls.index["checks"]

    def test_pinned_routes(self):
        catalogue = json.loads((self.root / "recovery/catalogue.json").read_bytes())
        lookup = {d["id"]: d for d in catalogue["scenarios"]}
        self.assertEqual(len(set(row["case"] for row in self.checks)), 10)
        for item in self.checks:
            c = item["case"]
            manifest = json.loads((self.root / item["file"]).read_bytes())
            self.assertEqual(manifest["case"], c)
            self.assertEqual(manifest["question"], item["question"])
            self.assertTrue(all(manifest[k] == v for k, v in lookup[c].items() if k != "id"))
            result = worker.check(self.root, self.pin, c, "check")
            self.assertEqual(result["authorized_actions"], [])
            self.assertEqual(result["decision"], "hold")
            self.assertEqual(result["requests_sent"], 0)
            self.assertIs(result["listed_bytes_match"], True)
            self.assertEqual(result["payload_bytes"], item["bytes"])
            self.assertLess(result["index_bytes"] + result["payload_bytes"], 100000)

    def test_subset_only(self):
        for item in self.checks:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()

                def obtain(rel):
                    p = root / rel
                    p.parent.mkdir(exist_ok=True, parents=True)
                    shutil.copyfile(self.root / rel, p)
                    return p

                for k in (worker.INDEX, worker.SELF, item["file"]):
                    obtain(k)
                c = item["case"]
                plan = worker.check(root, self.pin, c)
                self.assertIsNone(plan["listed_bytes_match"])
                self.assertFalse(worker.check(root, self.pin, c, "check")["listed_bytes_match"])
                for r in plan["files"]:
                    last = obtain(r["path"])
                self.assertTrue(worker.check(root, self.pin, c, "check")["listed_bytes_match"])
                last.write_bytes(last.read_bytes() + b" ")
                self.assertFalse(worker.check(root, self.pin, c, "check")["listed_bytes_match"])

    def test_rejected_inputs(self):
        for pin, case, mode in [("e"*64, "funding", "plan"), (self.pin, "funding", "send"),
                                 (self.pin, "../sdk", "plan"), (self.pin, "unknown", "check"),
                                 (None, "bounds", "check"), (self.pin, ["crew"], "check")]:
            result = worker.check(self.root, pin, case, mode)
            self.assertIs(result["listed_bytes_match"], False)
            self.assertNotIn("files", result)
        for name in ["//other", "sdk/../LICENSE", "sdk/./x", "sdk//x", "sdk/x?query=1",
                     "https://example.invalid", "unknown/receipt", "sdk/new\n", "verifiers/"]:
            with self.assertRaises(ValueError):
                worker.safe(name)

    def test_independent_pins(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            item = self.checks[0]
            for path in (worker.INDEX, worker.SELF, item["file"]):
                p = root / path
                p.parent.mkdir(exist_ok=True, parents=True)
                p.write_bytes((self.root / path).read_bytes())
            for path in (worker.INDEX, worker.SELF, item["file"]):
                p = root / path
                b = p.read_bytes()
                p.write_bytes(b + b"\n")
                result = worker.check(root, self.pin, item["case"])
                self.assertIs(result["listed_bytes_match"], False)
                p.write_bytes(b)

    def test_no_unlisted_targets(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            item = self.checks[0]
            c = item["case"]
            (root / "recovery/workers").mkdir(parents=True)
            (root / worker.SELF).write_bytes((self.root / worker.SELF).read_bytes())
            raw = (self.root / item["file"]).read_bytes()
            for action in ("missing", "duplicate", "escape", "count", "mode", "payment"):
                obj = json.loads(raw)
                index = json.loads((self.root / worker.INDEX).read_bytes())
                rows = obj["files"]
                if action == "missing":
                    rows[:] = [x for x in rows if x["path"] != obj["entry"]]
                elif action == "duplicate":
                    rows.append(rows[0])
                elif action == "escape":
                    rows[0]["path"] = "verifiers/../../escape"
                elif action == "count":
                    rows[0]["bytes"] = True
                elif action == "mode":
                    obj["authorized_actions"] = ["sign"]
                else:
                    obj["fee_atomic"] = "10"
                q = json.dumps(obj).encode()
                (root / item["file"]).write_bytes(q)
                index["checks"][0].update(sha256=digest(q), bytes=sum(r["bytes"] for r in rows))
                stub = json.dumps(index).encode()
                (root / worker.INDEX).write_bytes(stub)
                self.assertNotIn("files", worker.check(root, digest(stub), c))
