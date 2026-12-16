"""Local synthetic transfer fixtures only. Run from the project root with unittest."""
from copy import deepcopy
from hashlib import sha256
from itertools import combinations, permutations
import json
from pathlib import Path
import subprocess
import sys
import unittest

from sdk.agentguild_receipt_copy import (
    ASSET, EVENT, FIELDS, MAX_BYTES, NETWORK, check_copy, compare_json, make_copy,
)

ORIGINAL = sha256(b"fictional signed assignment A").hexdigest()
SECOND = sha256(b"fictional signed assignment B").hexdigest()
TRANSFER = dict(network=NETWORK, asset=ASSET, transaction="0x" + "b3" * 32,
                log_index=437, payer="0x" + "1c" * 20, pay_to="0x" + "2a" * 20,
                amount_atomic="12560")


def event(**changes):
    return {**TRANSFER, **changes}


def packet():
    return dict(assignment_sha256=ORIGINAL, event=event(),
                submitted=make_copy(ORIGINAL, event()))


def encode(value):
    return json.dumps(value, separators=(",", ":")).encode("ascii")


class TestCopy(unittest.TestCase):
    def verify(self, output, status):
        self.assertEqual(output["status"], status)
        self.assertTrue(output["observation_only"])
        for k in ["authorizes_submission", "authorizes_payment", "authorizes_replay",
                  "verified_job_binding", "verified_chain"]:
            self.assertIs(output[k], False)
        for sensitive in [TRANSFER["payer"], TRANSFER["transaction"], ORIGINAL, "extra_marker"]:
            self.assertNotIn(sensitive.encode(), encode(output))

    def test_no_mutation_and_exact_fields(self):
        x = event()
        copy = make_copy(ORIGINAL, x)
        self.assertEqual(copy, dict(assignment_sha256=ORIGINAL, **event(), amount_usdc="0.012560"))
        before = deepcopy(copy)
        self.verify(check_copy(ORIGINAL, x, copy), "same_copy")
        self.assertEqual(before, copy)
        self.assertEqual(x, event())

    def test_all_single_hex_substitutions(self):
        copy = make_copy(ORIGINAL, event())
        count = 0
        t = TRANSFER["transaction"]
        for i in range(2, 66):
            for digit in "0123456789abcdef":
                if digit == t[i]:
                    continue
                copy["transaction"] = t[:i] + digit + t[i+1:]
                out = check_copy(ORIGINAL, event(), copy)
                self.assertEqual(out["status"], "conflict")
                self.assertEqual(out["different_fields"], ["transaction"])
                count += 1
        self.assertEqual(count, 960)

    def test_wrong_but_complete_record_from_another_job(self):
        copy = make_copy(SECOND, event())
        out = check_copy(ORIGINAL, event(), copy)
        self.verify(out, "conflict")
        self.assertEqual(out["different_fields"], ["assignment_sha256"])

    def test_two_local_bindings_cannot_establish_exclusivity(self):
        # A caller that wrongly reuses one event can obtain two matching copies.
        # A separate, shared claim ledger must rule out that reuse.
        for job in (ORIGINAL, SECOND):
            out = check_copy(job, event(), make_copy(job, event()))
            self.verify(out, "same_copy")
            self.assertIs(out["verified_job_binding"], False)

    def test_block_log_index_is_not_an_array_position(self):
        copy = make_copy(ORIGINAL, event())
        copy["log_index"] = 0
        self.verify(check_copy(ORIGINAL, event(), copy), "conflict")
        ref = event(log_index=0)
        self.verify(check_copy(ORIGINAL, ref, make_copy(ORIGINAL, ref)), "same_copy")

    def test_other_event_same_tuple(self):
        # Six different transfers agree on amount, asset, payer and recipient.
        events = [event(transaction="0x" + sha256(str(i).encode()).hexdigest()) for i in range(6)]
        for ref, other in permutations(events, 2):
            out = check_copy(ORIGINAL, ref, make_copy(ORIGINAL, other))
            self.verify(out, "conflict")
            self.assertEqual(out["different_fields"], ["transaction"])

    def test_same_transaction_two_transfer_logs(self):
        out = check_copy(ORIGINAL, event(), make_copy(ORIGINAL, event(log_index=438)))
        self.verify(out, "conflict")
        self.assertEqual(out["different_fields"], ["log_index"])

    def test_same_display_other_units(self):
        copy = make_copy(ORIGINAL, event())
        copy["amount_atomic"] = "12560000"
        out = check_copy(ORIGINAL, event(), copy)
        self.verify(out, "conflict")
        self.assertEqual(out["different_fields"], ["amount_atomic"])

    def test_partial_only_proves_difference(self):
        partial = {"transaction": TRANSFER["transaction"]}
        self.verify(check_copy(ORIGINAL, event(), partial), "incomplete")
        out = check_copy(ORIGINAL, event(), dict(partial, amount_usdc="12.56"))
        self.verify(out, "conflict")
        self.assertEqual(out["different_fields"], ["amount_usdc"])
        self.assertEqual(len(out["missing_fields"]), len(FIELDS) - 2)

    def test_all_proper_subsets_incomplete(self):
        expected = make_copy(ORIGINAL, event())
        n = 0
        for size in range(len(FIELDS)):
            for keys in combinations(FIELDS, size):
                subset = {k: expected[k] for k in keys}
                self.verify(check_copy(ORIGINAL, event(), subset), "incomplete")
                n += 1
        self.assertEqual(n, 511)

    def test_consistent_amount_and_case_normalization(self):
        copy = make_copy(ORIGINAL, event())
        for key in ["payer", "pay_to", "asset", "transaction"]:
            copy[key] = "0x" + copy[key][2:].upper()
        copy["amount_usdc"] = "0.01256"
        self.verify(check_copy(ORIGINAL, event(), copy), "same_copy")
        self.assertEqual(make_copy(ORIGINAL, event(amount_atomic="1"))["amount_usdc"], "0.000001")
        self.assertEqual(make_copy(ORIGINAL, event(amount_atomic="1000000"))["amount_usdc"], "1.000000")

    def test_large_integers_stay_exact(self):
        for n in (2**53 + 1, 2**256 - 1):
            value = event(amount_atomic=str(n))
            copy = make_copy(ORIGINAL, value)
            self.assertEqual(copy["amount_usdc"].replace(".", ""), str(n))
            self.verify(check_copy(ORIGINAL, value, copy), "same_copy")
            copy["amount_atomic"] = str(n - 1)
            self.verify(check_copy(ORIGINAL, value, copy), "conflict")

    def test_atomic_and_decimal_rejections(self):
        row = make_copy(ORIGINAL, event())
        bad = (None, {}, [], True, 12560, 1.0, -1, "", "０", "01", "-1", "0", "1e2",
               "+1", "1 ", " 1", "1\n", "9" * 82)
        for key in ("amount_atomic", "amount_usdc"):
            for v in bad:
                self.verify(check_copy(ORIGINAL, event(), {**row, key: v}), "invalid_submission")
        for s in (".1", "1.", "1.0000000", "0.000000", "1.2e1", "1,000"):
            self.verify(check_copy(ORIGINAL, event(), dict(row, amount_usdc=s)), "invalid_submission")
        self.verify(check_copy(ORIGINAL, event(amount_atomic=str(2**256)), row), "invalid_reference")

    def test_index_and_hex_rejections(self):
        bad = {"log_index": (True, False, -1, 2**64, "437", 437.0),
               "transaction": ("0x"+"0"*64, "x"*64, "0x"+"z"*64, "0x"+"1"*63),
               "assignment_sha256": (None, "", ORIGINAL.upper(), "0"*64),
               "network": ("eip155:08453", "8453", None),
               "payer": ("0x"+"0"*40, "0x"+"e"*39)}
        for key, variants in bad.items():
            for value in variants:
                out = check_copy(ORIGINAL, event(), {key: value})
                self.verify(out, "invalid_submission")
                self.assertEqual(out["invalid_fields"], [key])

    def test_network_receiver_sender_and_asset(self):
        for k, v in {"network": "eip155:1", "asset": "0x"+"a"*40,
                     "payer": "0x"+"b"*40, "pay_to": "0x"+"c"*40}.items():
            out = check_copy(ORIGINAL, event(), {**make_copy(ORIGINAL, event()), k:v})
            self.verify(out, "conflict")
            self.assertEqual(out["different_fields"], [k])

    def test_wrong_reference(self):
        for r in [None, {}, event(network="eip155:1"), event(asset="0x"+"a"*40),
                  event(payer=TRANSFER["pay_to"]), event(fee="100"), event(log_index=True)]:
            self.verify(check_copy(ORIGINAL, r, {}), "invalid_reference")
        for key in EVENT:
            r = event()
            del r[key]
            self.verify(check_copy(ORIGINAL, r, {}), "invalid_reference")

    def test_unknown_fields_do_not_leak(self):
        p = packet()
        p["submitted"]["extra_marker"] = "extra_marker"
        self.verify(compare_json(encode(p)), "invalid_submission")
        self.verify(compare_json(encode(dict(p, extra_marker="extra_marker"))), "invalid_input")

    def test_duplicate_json_member_even_if_both_match(self):
        src = encode(packet())
        for key, value in [(b"log_index", b"437"), (b"assignment_sha256", encode(ORIGINAL))]:
            field = b'"' + key + b'":' + value
            self.assertIn(field, src)
            self.verify(compare_json(src.replace(field, field+b","+field)), "invalid_input")

    def test_only_exact_numbers(self):
        for v in (b"437.0", b"NaN", b"Infinity", b"4.37e2", b"-Infinity"):
            self.verify(compare_json(encode(packet()).replace(b":437", b":"+v)), "invalid_input")

    def test_json_errors(self):
        for v in [b" " * (MAX_BYTES+1), b"not json", b"{}", b"[]", b"[1]", b'{"broken":',
                  b'"\xff"', b"["*1200 + b"]"*1200, None, ""]:
            self.verify(compare_json(v), "invalid_input")
        self.verify(compare_json(encode(packet())), "same_copy")

    def test_cli(self):
        file = Path(__file__).resolve().parents[2]/"sdk"/"agentguild_receipt_copy.py"
        for raw, status, code in ((encode(packet()), "same_copy", 0),
                                  (encode(dict(packet(), submitted={})), "incomplete", 1),
                                  (b"untrusted extra_marker", "invalid_input", 1)):
            r = subprocess.run([sys.executable, "-ISB", str(file)], input=raw,
                               capture_output=True, timeout=5)
            self.assertEqual((r.returncode, r.stderr), (code, b""))
            self.verify(json.loads(r.stdout), status)


if __name__ == "__main__":
    unittest.main()
