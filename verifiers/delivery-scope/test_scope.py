"""All inputs are local and fictional. No external dependencies."""
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
from unittest import TestCase, main
from unittest.mock import patch

from demo import check, files, manifest, payload, toy, wire


class Scope(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = files()
        cls.doc = manifest(cls.data)
        cls.anchor = check.pin(cls.doc)

    def held(self, result):
        self.assertEqual(result["decision"], "hold")
        self.assertEqual(result["authorized_actions"], [])
        self.assertEqual(result["camera_freshness"], "unknown")
        self.assertIs(result["acceptance_proven"], False)
        self.assertIs(result["payment_authorized"], False)
        return result

    def case(self, rows, *, preview=payload(0)):
        return self.held(check.compare(self.anchor, self.doc, parts=rows, preview=preview))

    def test_vectors(self):
        sample = toy()
        self.assertEqual(sample, json.loads(Path(__file__).with_name("cases.json").read_bytes()))
        self.assertEqual(len(sample["cases"]), 13)
        self.assertEqual(sample["order_A"]["manifest_sha256"],
                         "61934a827f42e2bc5ce9c14a599863c2fee1c1b13097a5042dfffcc1c0e3d42b")
        self.assertEqual(sample["order_B"]["manifest_sha256"],
                         "cc1d25007d759a55f670faa7f5a2876a319d9b86c5110ce9e71c0e49fca1c095")

    def test_agreed(self):
        d = self.case(self.data)
        self.assertEqual((d["preview_integrity"], d["package_coverage"]["matched_once"]), ("matches", 64))
        self.assertEqual(d["package_coverage"]["status"], "matches")
        self.assertEqual(d["expected_manifest_sha256"], d["presented_manifest_sha256"])

    def test_cross_context(self):
        # Two issuers, offers, revisions and orders. All 16 have identical bytes.
        versions = []
        names = ["issuer", "offer", "revision", "order"]
        for m in product("AB", repeat=4):
            doc = manifest(self.data, **dict(zip(names, m)))
            versions.append((m, doc, check.pin(doc)))
        self.assertEqual(len(set(p for _, _, p in versions)), 16)
        accepted = stopped = 0
        for (a, _, pin), (b, proposed, _) in product(versions, repeat=2):
            if a == b:
                accepted += 1
                d = self.held(check.compare(pin, proposed, parts=self.data, preview=payload(0)))
                self.assertEqual(d["reason"], "package_matches")
            else:
                stopped += 1
                expected = next("wrong_" + key for i, key in enumerate(names) if a[i] != b[i])
                with patch.object(check, "_coverage", side_effect=AssertionError) as worker:
                    # Even unusable payloads cannot mask an earlier context error.
                    d = self.held(check.compare(pin, proposed, parts=object(), preview=object()))
                    worker.assert_not_called()
                self.assertEqual(d["reason"], expected)
                self.assertEqual((d["preview_integrity"], d["package_coverage"]["status"]),
                                 ("not_checked", "not_checked"))
        self.assertEqual((accepted, stopped), (16, 240))

    def test_identity_precedes_digest(self):
        b = manifest(self.data, offer="other")
        r = check.compare(self.anchor, b, parts=self.data, preview=payload(0))
        self.assertEqual(self.held(r)["reason"], "wrong_offer")
        self.assertNotEqual(r["expected_manifest_sha256"], r["presented_manifest_sha256"])
        matched = check.compare(check.pin(b), b, parts=self.data, preview=payload(0))
        self.assertEqual(self.held(matched)["reason"], "package_matches")

    def test_own_manifest_cannot_replace_pin(self):
        changed = list(self.data)
        changed[37] = ("37", payload(37, 0))
        doc = manifest(changed)
        with patch.object(check, "_coverage", side_effect=AssertionError):
            v = self.held(check.compare(self.anchor, doc, parts=changed, preview=payload(0)))
        self.assertEqual(v["reason"], "manifest_changed")
        # Trust boundary. A trusted party changing both the pin and the manifest
        # can approve a different set. Never derive that pin at delivery time.
        own = self.held(check.compare(check.pin(doc), doc, parts=changed))
        self.assertEqual(own["reason"], "package_matches")

    def test_duplicate(self):
        changed = self.data.copy()
        for n in range(1, 64):
            changed[n] = self.data[0]
            v = self.case(changed)
            self.assertEqual(v["preview_integrity"], "matches")
            p = v["package_coverage"]
            self.assertEqual((p["missing"], p["repeated"], p["changed"]), ([str(n)], ["0"], []))
            self.assertEqual((p["matched_once"], p["received_count"]), (62, 64))
            changed[n] = self.data[n]

    def test_relabeled_different_motion(self):
        for n in range(64):
            changed = list(self.data)
            changed[n] = (str(n), payload(n, (n + 1) % 64))
            p = self.case(changed)["package_coverage"]
            self.assertEqual((p["status"], p["changed"], p["order_matches"]), ("hold", [str(n)], True))
            self.assertEqual(p["matched_once"], 63)

    def test_duplicate_with_conflicting_bytes(self):
        extra = ("37", b"conflict")
        for rows in ([extra] + self.data, self.data + [extra]):
            p = self.case(rows)["package_coverage"]
            self.assertEqual((p["repeated"], p["changed"], p["matched_once"]), (["37"], ["37"], 63))

    def test_reorder(self):
        rows = self.data[::-1]
        p = self.case(rows)["package_coverage"]
        self.assertEqual((p["order_matches"], p["status"], p["matched_once"]), (False, "hold", 64))
        d = self.held(check.compare(self.anchor, manifest(rows), parts=rows))
        self.assertEqual(d["reason"], "manifest_changed")

    def test_preview_does_not_complete(self):
        d = self.case([])
        self.assertEqual((d["preview_integrity"], d["package_coverage"]["status"]), ("matches", "hold"))
        self.assertEqual(len(d["package_coverage"]["missing"]), 64)

    def test_scopes_independent(self):
        for incoming, expected in ((None, "missing"), (b"", "changed"), ("x", "invalid"),
                                   (payload(0).replace(b"\n", b"\r\n"), "changed")):
            d = self.case(self.data, preview=incoming)
            self.assertEqual((d["preview_integrity"], d["package_coverage"]["status"]), (expected, "matches"))
        doc = manifest(self.data, preview_sha256=None)
        d = self.held(check.compare(check.pin(doc), doc, parts=self.data, preview=b"anything"))
        self.assertEqual(d["preview_integrity"], "outside_scope")

    def test_identical_content_can_be_agreed(self):
        parts = [("a", b"data"), ("b", b"data")]
        doc = manifest(parts, preview_sha256=None)
        d = self.held(check.compare(check.pin(doc), doc, parts=parts))
        self.assertEqual(d["reason"], "package_matches")

    def test_extras(self):
        v = self.case(self.data + [("65", b"other")])["package_coverage"]
        self.assertEqual((v["unexpected"], v["status"]), (["65"], "hold"))

    def test_not_paths(self):
        for token in ("", "a/b", "../b", " a", "a\0b", "a\n", "ą", "a" * 97, True, 6):
            with self.assertRaises(ValueError):
                check.pin(manifest(self.data, order=token))
            self.assertEqual(self.case([(token, b"")])["reason"], "invalid_package")

    def test_bad_parts(self):
        for rows in (None, {1: b"bytes"}, [("1", 3)], [(object(), b"")], [["a", b"test"]],
                     [("a", b"abc")] * (check.MAX_ITEMS + 1)):
            self.assertEqual(self.case(rows)["reason"], "invalid_package")
        with patch.object(check, "MAX_BYTES", 3):
            self.assertEqual(self.case([("1", b"12"), ("2", b"34")])["reason"], "invalid_package")
            self.assertEqual(self.case([])["preview_integrity"], "invalid")

    def test_noncanonical_documents(self):
        d = self.doc
        inputs = (d + b"\n", b'{"order":"old",' + d[1:], b"x" * (check.MAX_DOC + 1),
                  b"\xff", "not bytes", b"[]", b'{"foo":NaN}', b"[" * 1200 + b"]" * 1200)
        for value in inputs:
            for a, b in ((self.anchor, value), (value, self.doc)):
                v = self.held(check.compare(a, b, parts=self.data))
                self.assertEqual(v["reason"], "invalid_context")
                self.assertEqual(v["package_coverage"], {"status": "not_checked"})

    def test_unusable_rosters(self):
        for x in ([], [["a", "0" * 64]], [["a", "A" * 64]], [["a", "a" * 63]],
                  [["a", None]], [["x", "a" * 64]] * 2,
                  [[str(n), "a" * 64] for n in range(check.MAX_ITEMS + 1)]):
            with self.assertRaises(ValueError):
                check.pin(manifest([], items=x))

    def test_unexpected_context_fields(self):
        for name in ("unknown", "secret", "use_wallet"):
            with self.assertRaises(ValueError):
                check.pin(manifest(self.data, **{name: "bad"}))
        plain = json.loads(self.anchor)
        plain.pop("issuer")
        self.assertEqual(check.compare(wire(plain), self.doc, parts=[])["reason"], "invalid_context")

    def test_case_sensitive_labels(self):
        parts = [("row", b"data"), ("ROW", b"change")]
        doc = manifest(parts)
        d = self.held(check.compare(check.pin(doc), doc, parts=parts))
        self.assertEqual(d["package_coverage"]["matched_once"], 2)

    def test_digest_is_for_raw_content(self):
        v = self.case([("0", payload(0).replace(b"\n", b"\r\n"))])
        self.assertEqual(v["package_coverage"]["changed"], ["0"])
        row = json.loads(self.doc)["items"][0]
        self.assertEqual(row, ["0", sha256(payload(0)).hexdigest()])


if __name__ == "__main__":
    main()
