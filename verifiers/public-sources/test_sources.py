"""Offline positive and negative controls. Run from this directory with unittest."""
from copy import deepcopy
from hashlib import sha256
import json
import unittest
from verify_sample import MANIFEST, TARGETS, SAMPLE, read
import agentguild_sources as api

RAW = SAMPLE.read_bytes()
DOC = json.loads(RAW)


def sha(b):
    return sha256(b).hexdigest()


def dump(d):
    return json.dumps(d, ensure_ascii=True, separators=(",", ":")).encode("ascii")


def refresh(doc):
    for s in doc["sources"]:
        s["payload_sha256"] = api.root(s["files"]) if s["files"] else None
    doc["payloads_sha256"] = api.root([[s["source"], s["payload_sha256"]] for s in doc["sources"]])
    return dump(doc)


def diff(other):
    b = refresh(other)
    return api.compare(RAW, b, first_digest=MANIFEST, second_digest=sha(b), targets=TARGETS)


class Local(unittest.TestCase):
    def test_late(self):
        r = api.inspect(RAW, digest=MANIFEST, targets=TARGETS)
        self.assertEqual((r["sources"], r["files"], r["observed"]), (5, 39, 5))
        self.assertTrue(r["past_reported_deadline"])
        self.assertFalse(r["authorizes_payment"] or r["independent_origin_proven"])

    def test_same_receipt(self):
        r = api.compare(RAW, RAW, first_digest=MANIFEST, second_digest=MANIFEST, targets=TARGETS)
        self.assertTrue(r["same_receipt"] and r["same_observer_label"])
        self.assertFalse(r["independent_origin_proven"] or r["authorizes_payment"])

    def test_distinct_pins(self):
        with self.assertRaises(ValueError):
            api.inspect(RAW, digest=MANIFEST, targets="0"*64)
        with self.assertRaises(ValueError):
            api.inspect(RAW+b" ", digest=MANIFEST, targets=TARGETS)
        with self.assertRaises(ValueError):
            read(SAMPLE, "0"*64)

    def test_unordered(self):
        d = deepcopy(DOC)
        d["sources"].reverse()
        with self.assertRaises(ValueError):
            diff(d)

    def test_missing_source(self):
        d = deepcopy(DOC)
        d["sources"].pop()
        with self.assertRaises(ValueError):
            diff(d)

    def test_duplicate_json(self):
        raw = b'{"purpose":"prospective",' + RAW[1:]
        with self.assertRaises(ValueError):
            api.inspect(raw, digest=sha(raw), targets=TARGETS)

    def test_changed_size_same_digest_or_wrong_transfer_format(self):
        for field, value in [("bytes", 5), ("sha256", "AB"*32), ("bytes", True),
                             ("name", "../bad"), ("name", "leaf/sub"),
                             ("name", "."), ("name", "a\r\nb")]:
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                d = deepcopy(DOC)
                d["sources"][2]["files"][0][field] = value
                diff(d)

    def test_response(self):
        for field, value in [("http",206), ("http",301), ("http",402), ("http",True),
                             ("http",None), ("complete",False), ("complete",1),
                             ("content_encoding","gzip"), ("status_detail","timeout"),
                             ("started","2090-09-11T01:01:00Z"), ("ended","no clock")]:
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                d = deepcopy(DOC)
                d["sources"][0]["reads"][0][field] = value
                diff(d)

    def test_duplicate_file(self):
        d = deepcopy(DOC)
        files = d["sources"][0]["files"]
        files.insert(1, files[0])
        with self.assertRaises(ValueError):
            diff(d)

    def test_duplicate_read(self):
        d = deepcopy(DOC)
        reads = d["sources"][3]["reads"]
        reads[0] = reads[1]
        with self.assertRaises(ValueError):
            diff(d)

    def test_tree(self):
        d = deepcopy(DOC)
        d["sources"][3]["reads"][4]["sha256"] = sha(b"other")
        with self.assertRaises(ValueError):
            diff(d)

    def test_no_revision(self):
        d = deepcopy(DOC)
        d["sources"][0]["revision"] = None
        with self.assertRaises(ValueError):
            diff(d)

    def test_bad_batch(self):
        d = deepcopy(DOC)
        d["payloads_sha256"] = "0"*64
        b = dump(d)
        with self.assertRaises(ValueError):
            api.inspect(b, digest=sha(b), targets=TARGETS)

    def test_blank_payload(self):
        d = deepcopy(DOC)
        d["sources"][0]["files"].clear()
        with self.assertRaises(ValueError):
            diff(d)

    def test_declared_unknown(self):
        d = deepcopy(DOC)
        s = d["sources"][0]
        s.update(state="unreadable", files=[])
        s["reads"][0].update(http=404)
        self.assertEqual(diff(d)["comparisons"][0]["outcome"], "unresolved")
        b = refresh(d)
        self.assertEqual(api.inspect(b, digest=sha(b), targets=TARGETS)["observed"], 4)

    def test_declared_unknown_must_be_empty(self):
        d = deepcopy(DOC)
        d["sources"][0]["state"] = "unreadable"
        with self.assertRaises(ValueError):
            diff(d)

    def test_aggregate(self):
        d = deepcopy(DOC)
        d["sources"][0]["reads"][0]["sha256"] = "4"*64
        d["sources"][1]["revision"] = "8"*40
        d["sources"][4]["files"][1]["sha256"] = "3"*64
        self.assertEqual([r["outcome"] for r in diff(d)["comparisons"]], [
            "same_files_response_differs", "same_files_revision_differs", "same_files_and_bodies",
            "same_files_and_bodies", "file_set_or_bytes_differ"])

    def test_clock(self):
        d = deepcopy(DOC)
        d["deadline"] = None
        self.assertIsNone(diff(d)["second_past_deadline"])
        d["deadline"] = DOC["sources"][3]["reads"][-1]["ended"]
        self.assertFalse(diff(d)["second_past_deadline"])
        d["deadline"] = DOC["sources"][3]["reads"][-1]["started"]
        self.assertTrue(diff(d)["second_past_deadline"])
        self.assertFalse(diff(d)["same_declared_deadline"])

    def test_local_file(self):
        d = deepcopy(DOC)
        data = b"synthetic data"
        f = d["sources"][0]["files"][1]
        f.update(bytes=len(data), sha256=sha(data))
        raw = refresh(d)
        def match(data, n, name):
            return api.match_file(raw, data, digest=sha(raw), targets=TARGETS, ordinal=n, name=name)
        self.assertTrue(match(data, 1, f["name"]))
        self.assertFalse(match(data+b" ", 1, f["name"]))
        self.assertFalse(match(data, 2, f["name"]))
        self.assertFalse(match(data, 1, f["name"]+".bak"))
        with self.assertRaises(ValueError):
            match(data, True, f["name"])

    def test_extra_fields(self):
        d = deepcopy(DOC)
        d.update(authorizes_payment=True)
        with self.assertRaises(ValueError):
            diff(d)


if __name__ == "__main__":
    unittest.main()
