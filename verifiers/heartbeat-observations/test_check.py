"""Offline tests. Optional saved inputs must contain public events only."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check as h


class Review(unittest.TestCase):
    def test_bip340_public_example(self):
        # Published BIP 340 test vector 0. Verification inputs only.
        public = bytes.fromhex("F9308A019258C31049344F85F89D5229B531C845836F99B08601F113BCE036F9")
        sig = bytes.fromhex("E907831F80848D1069A5371B402410364BDF1C5F8307B0084C55F1CE2DCA8215"
                            "25F66A4A85EA8B71E482A74F382D2CE5EBEEE8FDB2172F477DF4900D310536C0")
        self.assertTrue(h.verify(public, bytes(32), sig))
        self.assertFalse(h.verify(public, bytes(31), sig))
        self.assertFalse(h.verify(public, bytes(32), sig[:-1]))
        self.assertFalse(h.verify(public, bytes(32), sig[:-1] + b"\0"))

    def test_unknown(self):
        for v in (b"null", b"[]", b"[{}]", b'[{"id":"0"}]', b"[" * 1400, b"[]{}",
                  b" "*h.MAX + b"[]", b'"\xff"', b'{"a":1,"a":1}', b'Infinity', b"1e9999"):
            x = h.review(v)
            self.assertFalse(x["authorized_actions"])
            self.assertEqual(x["reason"], "invalid_input")
            self.assertEqual(x["decision"], "hold")

    def test_no_duplicates_in_content(self):
        with self.assertRaises(ValueError):
            h.load('{"scope":1,"scope":1}')

    def test_filter(self):
        q = json.loads(Path(__file__).with_name("filter.json").read_bytes())
        self.assertEqual(q, dict(kinds=[30078], ids=list(h.EXPECTED), limit=6))

    def test_boolean_time(self):
        with self.assertRaises(ValueError):
            h.event_id(dict(pubkey=h.STEWARD, created_at=True, kind=30078, tags=[], content=""))

    def test_content_precision(self):
        d = dict(pubkey=h.STEWARD, created_at=1, kind=30078, tags=[["d", h.HEART]], content='{"time":6}')
        self.assertNotEqual(h.event_id(d), h.event_id(dict(d, content='{"time":6.0}')))

    def test_addresses(self):
        self.assertEqual(h.EXPECTED[h.FIRST], h.EXPECTED[h.SECOND])
        self.assertNotEqual(h.EXPECTED[h.FIRST], h.EXPECTED[h.PRIOR])
        self.assertEqual(h.EXPECTED[h.PRIOR][1], h.EXPECTED[h.SECOND][1])


def test_saved(raw):
    """When supplied, require all six and test withholding and modification."""
    v = h.load(raw)
    base = h.review(raw)
    if base["reason"] != "fixed_sample_only" or len(v) != 6:
        raise ValueError("six distinct public events required")
    facts = base["observations"]
    if (facts["signed_gap_s"] != 34157 or facts["intervals_s"] != [360, 360, 21600, 21600]
            or facts["validity_s"] != [86400, 1440, 86400, 86400] or facts["both_match_will_interval"]
            or facts["previous_digest_links_first"] or facts["later_tool_digest_present"]):
        raise ValueError("fixture")
    def run(rows):
        return h.review(json.dumps(rows).encode("utf-8"))
    if run(v[::-1]) != base or run(v * 2) != base:
        raise ValueError("copies")
    for i, event in enumerate(v):
        rest = v[:i] + v[i+1:]
        a = run(rest)
        if a["reason"] != "incomplete" or a["missing"] != [event["id"]] or a["verified"] != 5:
            raise ValueError("omission")
        for edit in [dict(content=event["content"] + " "), dict(created_at=event["created_at"] + 1),
                     dict(sig="0" * 128), dict(kind=True), dict(tags=[]), dict(id="0" * 64)]:
            if run([dict(event, **edit)] + rest)["reason"] != "invalid_input":
                raise ValueError("change")
    print(json.dumps(dict(omissions=6, mutations=36, controls=2, verified=base["verified"])))


if __name__ == "__main__":
    if sys.argv[1:] == ["--saved"]:
        test_saved(sys.stdin.buffer.read(h.MAX + 1))
    else:
        unittest.main()
