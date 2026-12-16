"""Negative controls for the offline queue comparison."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import queue_visibility as q


class Coverage(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = q.invoke(False)
        cls.edit = q.invoke(True)

    def read(self, visible):
        return self.edit if visible else self.base

    def test_unseen_queue_append(self):
        observed = []
        def recorder(visible):
            observed.append(visible)
            return self.read(visible)
        lines, first, second = q.experiment(recorder)
        self.assertEqual(observed, [False, True, False, False])
        self.assertIn("unseen_queue_append local=consistent_at_check reference=changed "
                      "coverage=missed_change permissions=none", lines)
        self.assertEqual(first["M2"], first["T9"])
        self.assertEqual(first["M2"], first["D4"])
        self.assertNotEqual(first["M2"], first["H6"])
        self.assertNotEqual(second["T9"], second["M2"])
        self.assertEqual(second["H6"], second["T9"])
        self.assertIsNone(second["D4"])

    def test_only_a_local_edit_bit_crosses_the_process_boundary(self):
        with patch.object(q.subprocess, "run") as call:
            call.return_value.stdout = self.base
            self.assertEqual(q.invoke(False), self.base)
            args, kwargs = call.call_args
            self.assertEqual(args, ([q.sys.executable, "-B", str(Path(q.__file__).resolve()), "--base"],))
            self.assertEqual(kwargs, dict(stdin=q.subprocess.DEVNULL, stdout=q.subprocess.PIPE,
                                          timeout=20, check=True))
        for value in (0, 1, None, "True", []):
            self.assertRaises(ValueError, q.invoke, value)

    def test_inputs_frozen_before_comparison(self):
        calls = []
        original = q.compare
        def compare(*args):
            self.assertEqual(calls.count("read"), 4)
            calls.append("compare")
            return original(*args)
        def monitor(added):
            calls.append("read")
            return self.read(added)
        with patch.object(q, "compare", side_effect=compare):
            q.experiment(monitor)
        self.assertEqual(calls, ["read"]*4 + ["compare"]*4)

    def test_unknown_is_no_agreement(self):
        for sample in (self.base, self.edit):
            self.assertIn("reference=missing coverage=unknown", q.compare(sample, None))
            self.assertRaises(ValueError, q.compare, sample, b"")
            self.assertRaises(ValueError, q.compare, sample, b"null")

    def test_wrong_hold_is_no_detection(self):
        saved = json.loads(self.base)
        saved["history"]["verdict"] = "hold"
        self.assertIn("coverage=hold_unexplained", q.compare(q.wire(saved), q.reference(3)))
        self.assertIn("coverage=unexpected_hold", q.compare(q.wire(saved), q.reference(2)))

    def test_permissions_and_missing_history_stop_the_run(self):
        for field in q.DENIED:
            for inner in (True, False):
                for bad in (True, 0, "", None):
                    saved = json.loads(self.base)
                    (saved["history"] if inner else saved)[field] = bad
                    self.assertRaises(ValueError, q.compare, q.wire(saved), q.reference(2))
        for field, bad in [("recorded", 1), ("revision_sha256", "0"*64),
                           ("workers_sha256", "0"*64), ("verdict", "pass")]:
            saved = json.loads(self.base)
            saved["history"][field] = bad
            self.assertRaises(ValueError, q.compare, q.wire(saved), q.reference(2))

    def test_stop_on_bytes_or_generation_change(self):
        for value in (self.base, self.edit):
            self.assertRaises(ValueError, q.experiment, lambda edit: value)
        altered = json.loads(self.base)
        altered["generation"] += 1
        self.assertRaises(ValueError, q.experiment, lambda visible: self.edit if visible else q.wire(altered))
        order = iter([self.base, self.edit, self.base, self.base + b"\n"])
        self.assertRaises(ValueError, q.experiment, lambda visible: next(order))

    def test_revision_includes_the_whole_work(self):
        old = q.reference(2)
        for mutate in ("basis", "generation", "id", "revision", "count", "order"):
            doc = json.loads(old)
            if mutate == "basis":
                doc["basis"] = "0"*64
            elif mutate == "generation":
                doc["generation"] += 1
            elif mutate == "count":
                doc["deferred"].pop()
            elif mutate == "order":
                doc["deferred"].reverse()
            else:
                doc["deferred"][0][mutate] = "0"*64
            self.assertEqual(q.revision(q.wire(doc)) == q.revision(old), mutate == "order")

    def test_published_pages_are_reproducible(self):
        _, first, second = q.experiment(self.read)
        pages = q.sheets(first, second)
        q.verify(pages)
        self.assertEqual(len(pages), 2)
        self.assertTrue(all(label.encode() not in pages["page-1.json"] for label in
                            ("missed_change", "caught_change", "unknown", "agrees_on_fixture")))
        with TemporaryDirectory() as d:
            for name, data in pages.items():
                (Path(d)/name).write_bytes(data + b"\n")
            self.assertRaises(ValueError, q.verify, pages, Path(d))
