from hashlib import sha256
from itertools import combinations
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import route
import verify


class Catalogue(unittest.TestCase):
    def setUp(self):
        self.index = json.loads(route.CATALOGUE.read_bytes())
        self.cases = self.index["scenarios"]

    def response(self, name, available=None):
        d = route.route(json.dumps(dict(problem=name, available=available or [])).encode())
        self.assertEqual(d["decision"], "hold")
        self.assertEqual(d["authorized_actions"], [])
        self.assertEqual(d["fee_atomic"], "0")
        self.assertIs(d["evidence_verified"], False)
        return d

    def test_exact_problems_and_paths(self):
        self.assertEqual(len(self.cases), 33)
        self.assertEqual(sum(c["tests"] for c in self.cases), 895)
        entry = verify.content(verify.ROOT, "recovery/swarm.json")
        self.assertLessEqual(len(entry), 1536)
        short = json.loads(entry)
        self.assertEqual(short["authorized_actions"], [])
        self.assertFalse(short["network"])
        self.assertEqual(short["decision"], "hold")
        self.assertEqual([v["case"] for v in short["checks"]], ["quote", "swarm", "split"])
        for item in short["checks"]:
            decision = self.response(item["problem"])
            self.assertEqual(decision["case"], item["case"])
            self.assertEqual(Path(decision["guide"]).parent, Path(item["service"]).parent)
            self.assertTrue(json.loads(verify.content(verify.ROOT, item["service"])))
        controls = next(c for c in self.cases if c["id"] == "billing")["coverage"]
        for k in ("guide", "experiment", "plan", "local", "comparison"):
            self.assertTrue(verify.content(verify.ROOT, controls[k]))
        plan = json.loads(verify.content(verify.ROOT, controls["plan"]))
        self.assertEqual(controls["expected_failure"], plan["expected_failure"])
        for c in self.cases:
            for k in ("entry", "guide", "example"):
                self.assertTrue(verify.content(verify.ROOT, c[k]))
            if "service" in c:
                self.assertTrue(verify.content(verify.ROOT, c["service"]))
            for term in [c["id"], c["name"], *c["aliases"]]:
                for spelling in (term, term.upper(), term.replace(" ", "-"), term.replace(" ", "_")):
                    r = self.response(spelling)
                    self.assertEqual(r["case"], c["id"])
                    self.assertEqual(r["missing"], c["requires"])

    def test_every_subset(self):
        for c in self.cases:
            needs = c["requires"]
            self.assertEqual(len(needs), len(set(needs)))
            for n in range(len(needs)+1):
                for present in combinations(needs, n):
                    r = self.response(c["id"], present)
                    self.assertEqual(r["missing"], [x for x in needs if x not in present])
                    self.assertEqual(r["reason"], "missing_evidence" if n < len(needs) else "check_locally")

    def test_invalid_and_unrecognized(self):
        for raw in [None, "{}", b"", b"[]", b"{}", b"\xff", b"X"*1025,
                    b'{"problem":"invoice","problem":"billing","available":[]}',
                    b'{"problem":"receipt","available":null}', b'{"problem":"invoice","available":{} }',
                    b'{"problem":"receipt","available":["issuer","issuer"]}',
                    b'{"problem":"invoice","available":[],"actual_invoice":"private"}',
                    b'{"problem":"reconcile","available":[1]}']:
            out = route.route(raw)
            self.assertEqual(out["reason"], "invalid_input_or_catalogue")
            self.assertNotIn("private", json.dumps(out))
            self.assertEqual(out["authorized_actions"], [])
        self.assertEqual(self.response("invoice", ["caller"])["reason"], "unrecognized_evidence")
        for text in ("payment", "duplicate payment and invoice", "unknown-task"):
            self.assertEqual(self.response(text)["reason"], "select_one_catalogue_problem")

    def test_duplicate_route_or_absent_catalogue(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)/"catalogue.json"
            with patch.object(route, "CATALOGUE", p):
                self.assertNotIn("case", self.response("invoice"))
                p.write_text(json.dumps({"scenarios": self.cases*2}))
                self.assertNotIn("case", self.response("invoice"))

    def test_verify_pin_and_tampering(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            dest = root/"recovery"
            dest.mkdir()
            rows = []
            for name in ("catalogue.json", "verify.py", "route.py"):
                raw = name.encode()
                (dest/name).write_bytes(raw)
                rows.append({"path": "recovery/"+name, "bytes": len(raw), "sha256": sha256(raw).hexdigest()})
            data = json.dumps({"schema": "agent-guild/recovery-files/v1", "files": rows}).encode()
            pin = sha256(data).hexdigest()
            (dest/"files.json").write_bytes(data)
            self.assertEqual(verify.verify(root, pin)["count"], 3)
            self.assertRaises(ValueError, verify.verify, root, "0"*64)
            (dest/"route.py").write_bytes(b"changed!")
            self.assertRaises(ValueError, verify.verify, root, pin)
            for bad in ("recovery/../recovery/verify.py", "./route.py", "/verify.py", "recovery//verify.py"):
                self.assertRaises(ValueError, verify.content, root, bad)
            (dest/"route.py").write_bytes(b"route.py")
            for i in range(238):
                name = "recovery/t"+str(i)
                (root/name).write_bytes(b"x")
                rows.append(dict(path=name, bytes=1, sha256=sha256(b"x").hexdigest()))
            for count in (176, 177, 240, 241):
                data = json.dumps({"schema": "agent-guild/recovery-files/v1", "files": rows[:count]}).encode()
                (dest/"files.json").write_bytes(data)
                pin = sha256(data).hexdigest()
                if count <= 240:
                    self.assertEqual(verify.verify(root, pin)["count"], count)
                else:
                    self.assertRaises(ValueError, verify.verify, root, pin)
            over = [dict(t, bytes=524288) for t in rows[:5]]
            data = json.dumps({"schema": "agent-guild/recovery-files/v1", "files": over}).encode()
            with patch.object(verify, "content", return_value=data) as access:
                self.assertRaises(ValueError, verify.verify, root, sha256(data).hexdigest())
                self.assertEqual(access.call_count, 1)
