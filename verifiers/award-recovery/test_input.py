"""The CLI accepts data only and has no destination or journal controls."""
import json
from pathlib import Path
import subprocess
import sys
import unittest

from example import encode, sample
from read import run


class PacketTests(unittest.TestCase):
    def setUp(self):
        x = sample()
        self.packet = dict(award=x["award"], left=x["observation"],
                           right=x["observation"], listing_signature=None)

    def test_success(self):
        self.assertEqual(run(encode(self.packet))["listing"], "not_supplied")
        self.packet["listing_signature"] = self.packet["left"]["signature"]
        self.assertEqual(run(encode(self.packet))["listing"], "matched")

    def test_no_paths_or_extra_controls(self):
        for k in ("db", "url", "command", "token"):
            self.assertEqual(run(encode(dict(self.packet, **{k:"unused"})))["state"], "hold")

    def test_malformed(self):
        for bad in (b"", b"\xff", b"{}", b"[]"*270001, b"[[[", b'{"a":1,"a":2}',
                    b'{"x":Infinity}', b"["*2000+b"]"*2000):
            self.assertEqual(run(bad)["state"], "hold")

    def test_duplicate_nested_key(self):
        data = encode(self.packet).replace(b'"slot":118', b'"slot":118,"slot":118', 1)
        self.assertEqual(run(data)["state"], "hold")

    def test_process_status_and_no_untrusted_output(self):
        for data, code in ((encode(self.packet),0), (b'{"untrusted":"sample"}',2)):
            p = subprocess.run([sys.executable, str(Path(__file__).with_name("read.py"))],
                               input=data, capture_output=True, timeout=20)
            self.assertEqual((p.returncode, p.stderr), (code, b""))
            self.assertNotIn(b"untrusted", p.stdout)
            self.assertNotIn(self.packet["left"]["signature"].encode(), p.stdout)
            self.assertNotIn(self.packet["award"]["worker"].encode(), p.stdout)
            self.assertFalse(json.loads(p.stdout)["authorizes_signature"])


if __name__ == "__main__":
    unittest.main()
