"""Synthetic offline tests. Run python3 -IB test_lookup.py."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import registry_lookup as reg  # noqa: E402


def encode(x):
    return json.dumps(x).encode()


PIN = {
    "name": "io.github.example/payment-check", "version": "1.2.3",
    "remotes": [{"type": "streamable-http", "url": "https://example.org/mcp/"}],
    "_meta": {"example": {"free": True}}
}
STATE = {"status": "active", "isLatest": True}
EXACT = {"server": PIN, "_meta": {reg.OFFICIAL: STATE}}
OTHER = {"server": dict(PIN, name="io.github.other/payment-check")}
RAW, EXACT_RAW, PHRASE = encode(PIN), encode(EXACT), "Payment check"


def page(*rows, **fields):
    return encode({"servers": rows, "metadata": dict({"count": len(rows)}, **fields)})


def audit(literal, fallback):
    return reg.inspect(RAW, EXACT_RAW, PHRASE, {"literal": literal, "hyphenated": fallback})


class Registry(unittest.TestCase):
    def held(self, result):
        self.assertEqual(result["status"], "hold")
        self.assertIs(result["call_authorized"], False)
        self.assertEqual(set(result), {"status", "call_authorized", "reason"})

    def test_one_direct_get(self):
        self.assertEqual(reg.plan(RAW), {"exact": reg.API +
                                         "/io.github.example%2Fpayment-check/versions/latest"})
        good = reg.inspect(RAW, EXACT_RAW)
        self.assertEqual(good["status"], "metadata_match")
        self.assertIs(good["call_authorized"], False)
        self.assertNotIn("search", good)

    def test_phrase_retained(self):
        urls = reg.plan(RAW, "A  Public Name")
        self.assertEqual(urls["literal"], reg.API + "?search=A%20%20Public%20Name&version=latest&limit=100")
        self.assertEqual(urls["hyphenated"], reg.API + "?search=A-Public-Name&version=latest&limit=100")

    def test_already_hyphenated(self):
        word = "payment-check"
        self.assertEqual(set(reg.plan(RAW, word)), {"exact", "literal"})
        result = reg.inspect(RAW, EXACT_RAW, word, {"literal": page(EXACT)})
        self.assertTrue(result["search"]["target_seen"])

    def test_restrict_search(self):
        for q in ("", "aa", " abc", "abc ", "a#b", "aa/bb", "xxx&version=other", "a"*65,
                  "xyz\n", "a\tb", "a%20b", "ååå", [], 0):
            with self.subTest(q=q), self.assertRaises(ValueError):
                reg.plan(RAW, q)

    def test_bad_pin_names(self):
        for name in ("", "noslash", "//xx", "../xx", "a/b/c", "a/b?c", "a/b%2F", "a/@b"):
            self.held(reg.inspect(encode(dict(PIN, name=name)), EXACT_RAW))

    def test_bad_pin_urls(self):
        for url in ("", "https://", "http://example.org", "https://foo:0", "https://a\\b",
                    "https://user@foo/", "https://a:abc", "https://a/?s", "https://abc#b",
                    "https://a/\r\n", "https://a%20b"):
            pinned = deepcopy(PIN)
            pinned["remotes"][0]["url"] = url
            self.held(reg.inspect(encode(pinned), encode(dict(EXACT, server=pinned))))

    def test_scope(self):
        for opts in ({"remotes": []}, {"remotes": PIN["remotes"]*2}, {"remotes": [{}]},
                     {"remotes": [True]}, {"packages": []}, {"version": False}, {"version": " "}):
            value = dict(PIN, **opts)
            self.held(reg.inspect(encode(value), encode(dict(EXACT, server=value))))

    def test_exact_ignores_order(self):
        b = json.dumps(EXACT, sort_keys=True, indent=2).encode()
        self.assertEqual(reg.inspect(RAW, b)["status"], "metadata_match")

    def test_official_metadata(self):
        for meta in (None, True, {}, {"active": True}, {reg.OFFICIAL: []}, {"publisher": STATE}):
            self.held(reg.inspect(RAW, encode(dict(EXACT, _meta=meta))))

    def test_status(self):
        for status in ("deleted", "deprecated", "ACTIVE", True, None):
            bad = dict(EXACT, _meta={reg.OFFICIAL: dict(STATE, status=status)})
            self.held(reg.inspect(RAW, encode(bad)))

    def test_latest_flag(self):
        for flag in (False, 1, "true", None):
            bad = dict(EXACT, _meta={reg.OFFICIAL: dict(STATE, isLatest=flag)})
            self.held(reg.inspect(RAW, encode(bad)))

    def test_identity(self):
        for change in ({"name": "io.github.other/payment-check"}, {"version": "1.2.4"},
                       {"description": "override"}, {"_meta": {"example": {"free": 1}}}):
            self.held(reg.inspect(RAW, encode(dict(EXACT, server=dict(PIN, **change)))))

    def test_endpoint(self):
        for val in ("https://example.org/mcp", "https://example.org.evil.invalid/mcp/"):
            bad = deepcopy(EXACT)
            bad["server"]["remotes"][0]["url"] = val
            self.held(reg.inspect(RAW, encode(bad)))
            self.held(audit(page(bad), page(EXACT)))

    def test_third_party_name_sorted_before_target(self):
        result = audit(page(), page(OTHER, EXACT))
        self.assertTrue(result["search"]["target_seen"])
        self.assertEqual(result["search"]["unique_names_seen"], 2)
        self.assertFalse(result["search"]["pages"]["literal"]["on_page"])
        self.assertTrue(result["search"]["pages"]["hyphenated"]["on_page"])
        self.assertNotIn("io.github.other", str(result))

    def test_duplicates_across_queries(self):
        result = audit(page(OTHER, EXACT), page(EXACT, OTHER))
        self.assertEqual(result["search"]["unique_names_seen"], 2)

    def test_miss_is_separate(self):
        result = audit(page(), page(OTHER))
        self.assertEqual(result["status"], "metadata_match")
        self.assertFalse(result["search"]["target_seen"])

    def test_truncated_miss(self):
        result = audit(page(OTHER, nextCursor="untrusted"), page())
        self.assertTrue(result["search"]["incomplete"])
        self.assertFalse(result["search"]["target_seen"])
        self.assertNotIn("untrusted", str(result))

    def test_truncated_hit(self):
        data = audit(page(), page(EXACT, nextCursor="more"))["search"]
        self.assertTrue(data["incomplete"])
        self.assertTrue(data["target_seen"])

    def test_invalid_pages(self):
        for invalid in (page(count=True), page(OTHER, count=0), page(nextCursor=0),
                        page(nextCursor=""), page(None), page({}), page(*[EXACT]*101),
                        page({"server": {"name": None}}), encode({"servers": []}), b"[1]"):
            self.held(audit(page(EXACT), invalid))

    def test_duplicate_name(self):
        self.held(audit(page(), page(EXACT, EXACT)))
        self.held(audit(page(), page(OTHER, OTHER)))
        self.held(audit(page(EXACT), page({"server": dict(PIN, name=PIN["name"].upper())})))

    def test_no_search_can_override_exact(self):
        self.held(reg.inspect(RAW, encode(OTHER), PHRASE,
                              {"literal": page(EXACT), "hyphenated": page(EXACT)}))

    def test_page_must_agree(self):
        self.held(audit(page(EXACT), page({"server": PIN})))
        bad = dict(EXACT, server=dict(PIN, version="1.2.2"))
        self.held(audit(page(bad), page(EXACT)))

    def test_missing_or_unexpected_pages(self):
        for pages in (None, {}, {"literal": page()}, {"hyphenated": page(), "x": page()}):
            self.held(reg.inspect(RAW, EXACT_RAW, PHRASE, pages))
        self.held(reg.inspect(RAW, EXACT_RAW, pages={"literal": page()}))

    def test_untrusted_bytes(self):
        for malformed in (None, b"", b"\xff", b"[]", b" "*reg.LIMIT + b"x",
                          b"["*4000 + b"]"*4000, b'{"x":1,"x":2}', b'{"x":NaN}',
                          b'{"x":1e999}', b'{"x":0.125}', b'{"x":Infinity}', b'{"x":-123.4}'):
            self.held(reg.inspect(RAW, malformed))

    def test_duplicate_hidden_under_valid_metadata(self):
        bad = EXACT_RAW.replace(b'"free": true', b'"free": false, "free": true')
        self.assertNotEqual(bad, EXACT_RAW)
        self.held(reg.inspect(RAW, bad))

    def test_command(self):
        with tempfile.TemporaryDirectory() as d:
            file = Path(d, "pin.json")
            file.write_bytes(RAW)

            def invoke(body, *args):
                run = subprocess.run([sys.executable, "-IB", str(ROOT / "registry_lookup.py"),
                                      str(file), *args], input=body, capture_output=True, timeout=10)
                self.assertFalse(run.stderr)
                return run.returncode, json.loads(run.stdout)

            self.assertEqual(invoke(EXACT_RAW), (0, reg.inspect(RAW, EXACT_RAW)))
            code, status = invoke(b"error")
            self.assertEqual(code, 2)
            self.held(status)
            self.assertIn("requests", invoke(b"", "--plan", "--phrase", PHRASE)[1])
            self.held(invoke(EXACT_RAW, "--phrase", PHRASE)[1])
            literal, fallback = Path(d, "a"), Path(d, "b")
            literal.write_bytes(page())
            fallback.write_bytes(page(OTHER, EXACT))
            self.assertEqual(invoke(EXACT_RAW, "--phrase", PHRASE, "--literal", str(literal),
                                    "--hyphenated", str(fallback)),
                             (0, audit(page(), page(OTHER, EXACT))))


if __name__ == "__main__":
    unittest.main()
