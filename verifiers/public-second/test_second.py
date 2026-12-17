"""No network, accounts or real ledger inputs."""
import json
from pathlib import Path
from unittest import TestCase, main
from unittest.mock import patch

import rlp
from eth_hash.auto import keccak

from demo import CLOCK, USDC, assemble, example, label, party, review, sample, saved, window as w


def update(raw, *path):
    obj = json.loads(raw)
    target = obj
    for key in path[:-2]:
        target = target[key]
    target[path[-2]] = path[-1]
    return w._dump(obj)


def original():
    return [b[1] for b in json.loads(sample()[1])["blocks"]]


def using(rpc, *, scope="all"):
    headers = json.loads(sample()[0])["blocks"]
    blocks = []
    for rows, h in zip(original(), headers):
        records, pos = [], 0
        for j, row in enumerate(rows):
            tx, kind, ok, gas, events = row[:5]
            coords = dict(transactionHash=tx, transactionIndex=hex(j),
                          blockHash=h["hash"], blockNumber=h["number"])
            logs = []
            for a, t, data in events:
                logs.append(dict(coords, logIndex=hex(pos), address=a, topics=t, data=data,
                                 removed=False, blockTimestamp="0x0"))
                pos += 1
            r = dict(coords, type=hex(kind), status=hex(ok), cumulativeGasUsed=hex(gas),
                     logs=logs, logsBloom=f"0x{w._encode(row)[1]:0512x}")
            if kind == 126:
                r.update(depositNonce=hex(row[5]), depositReceiptVersion="0x1")
            records.append(r)
        blocks.append(records)
    rpc(blocks)
    return w.make_packet(CLOCK, blocks, scope=scope)


class Second(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.h, cls.p = sample()

    def held(self, result):
        self.assertEqual(result["decision"], "hold")
        self.assertEqual(result["authorized_actions"], [])
        for row in [result, *result["results"]]:
            self.assertTrue(all(row[k] is False for k in (
                "authorizes_payment", "authorizes_replay", "delivery_proven", "payment_proven")))

    def closed(self, h=None, p=None, second=CLOCK, attempts=None):
        result = w.recover(self.h if h is None else h, self.p if p is None else p,
                           second=second, attempts=[saved()] if attempts is None else attempts)
        self.held(result)
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["results"], [])

    def test_offline(self):
        with patch.object(w.direct, "_rpc", side_effect=AssertionError) as socket:
            out = review((self.h, self.p))
            socket.assert_not_called()
        self.held(out)
        self.assertEqual((out["status"], out["receipt_count"], out["log_count"]),
                         ("matches_supplied_headers", 7, 8))
        one, = out["results"]
        self.assertEqual((one["status"], one["transaction"], one["authorization_log_index"],
                          one["transfer_log_index"]), ("matched_finalized_transfer", label(143), 6, 7))
        self.assertNotIn(saved()["nonce"], json.dumps(out))
        self.assertNotIn(saved()["payer"], json.dumps(out))

    def test_vector(self):
        path = Path(__file__).with_name("result.json")
        self.assertEqual(json.loads(path.read_bytes()), example())
        self.assertEqual(example()["packet_sha256"],
                         "ec1d310e82642e07e86cc8307cad3af3a8b92f8535cc3d91fd4065c341b9d213")

    def test_one_event_for_32_workers(self):
        out = review((self.h, self.p), attempts=[saved()] * 32)
        self.assertEqual((len(out["results"]), out["unique_transfers"]), (32, 1))
        self.held(out)

    def test_two_distinct_authorizations(self):
        rows = original()
        pay = rows[2][-1][4]
        other = [[USDC, [w.direct.USED, label(1001), label(78)], "0x"], pay[1]]
        rows[2].append([label(144), 2, 1, 150000, other])
        out = review(assemble(rows), attempts=[saved(), dict(saved(), nonce=label(78))])
        self.assertEqual(out["unique_transfers"], 2)
        self.assertEqual([r["transfer_log_index"] for r in out["results"]], [7, 9])
        self.held(out)

    def test_repeated_reference(self):
        out = review(sample(repeat=True))
        self.assertEqual(out["results"][0]["reason"], "ambiguous_authorization")
        self.assertEqual(out["unique_transfers"], 0)
        self.held(out)

    def test_other_results(self):
        for case, status in (("canceled", "cancellation_observed"), ("none", "unknown"),
                             ("routed", "conflict")):
            with self.subTest(case=case):
                out = review(sample(mode=case))
                self.assertEqual(out["results"][0]["status"], status)
                self.assertEqual(out["unique_transfers"], 0)
                self.held(out)

    def test_changed_terms(self):
        cases = [dict(saved(), **kw) for kw in (
            {"payer": party(1003)}, {"nonce": label(88)}, {"amount_atomic": "5001"},
            {"payee": party(1003)})]
        out = review((self.h, self.p), attempts=cases)
        self.assertEqual([r["status"] for r in out["results"]],
                         ["unknown", "unknown", "conflict", "conflict"])
        self.assertEqual(out["unique_transfers"], 0)
        self.held(out)

    def test_refuse_extra_or_missing_data(self):
        partial = saved()
        partial.pop("nonce")
        for batch in ([], [saved()] * 33, [dict(saved(), raw="x")], [partial], [saved(), partial],
                      [dict(saved(), amount_atomic=5000)], [dict(saved(), payee=saved()["payer"])]):
            with self.subTest(size=len(batch)):
                self.closed(attempts=batch)

    def test_trust_boundary(self):
        h, p = sample(silent=False)
        self.closed(p=p)
        self.closed(h=h)
        # A different independently supplied history can be internally consistent.
        a, b = [review(x)["results"][0] for x in ((h, p), (self.h, self.p))]
        for k in ("transaction", "transfer_log_index", "status"):
            self.assertEqual(a[k], b[k])
        self.assertNotEqual(a["block_hash"], b["block_hash"])

    def test_changed_silent_status_only(self):
        x = update(self.p, "blocks", 2, 1, 1, 2, 0)
        self.closed(p=x)
        self.assertEqual(len(x), len(self.p))

    def test_coordinated_tx_relabeling(self):
        p = update(self.p, "blocks", 2, 1, 2, 0, label(909))
        h = update(self.h, "blocks", 2, "transactions", 2, label(909))
        self.closed(p=p)
        self.closed(h=h)
        # Receipt roots omit transaction hashes. Control shows why the trusted
        # order and hash list must be obtained independently, even for one log.
        self.assertEqual(review((h, p))["results"][0]["transaction"], label(909))

    def test_all_positions(self):
        for i, (_, rows) in enumerate(json.loads(self.p)["blocks"]):
            for j in range(len(rows)):
                with self.subTest(i=i, j=j):
                    self.closed(p=update(self.p, "blocks", i, 1, rows[:j] + rows[j + 1:]))
                    self.closed(p=update(self.p, "blocks", i, 1, rows + rows[j:j + 1]))

    def test_receipt_mutations(self):
        for changes in ((0, 5, 8), (0, 6, 0), (0, 1, 4), (0, 3, -1), (0, 2, False),
                        (1, 3, 50000), (1, 3, 10), (1, 1, 127), (1, 1, 1),
                        (2, 2, 0), (2, 1, True), (2, 1, 4), (2, 1, 3), (2, 3, 2**64),
                        (2, 4, 1, 2, label(5)), (2, 4, 1, 1, 2, label(1005)),
                        (2, 4, 1, 0, party(199)), (2, 4, 1, 0, "0x1"),
                        (2, 4, 0, 1, 2, label(78)), (2, 4, 0, 1, [label(1)] * 5)):
            with self.subTest(path=changes):
                self.closed(p=update(self.p, "blocks", 2, 1, *changes))

    def test_invalid_wire(self):
        bad = [b"", b"[]", self.p + b"\n", b'{"second":1,' + self.p[1:],
               b"[" * 2000 + b"]" * 2000, b"\xff", b'{"second":NaN}',
               b"x" * (w.MAX_BODY + 1), b"null", b"true"]
        for raw in bad:
            with self.subTest(length=len(raw)):
                self.closed(p=raw)
                self.closed(h=raw)

    def test_header_mutations(self):
        for key, value in (("hash", label(0)), ("parentHash", label(599)),
                           ("receiptsRoot", label(519)), ("gasUsed", "0x01"),
                           ("timestamp", hex(CLOCK + 1)), ("timestampMs", hex(CLOCK * 1000 + 401)),
                           ("logsBloom", "0x" + "00" * 256), ("transactions", [label(1)] * 3)):
            with self.subTest(key=key):
                self.closed(h=update(self.h, "blocks", 2, key, value))
        for k, v in (("hash", label(5)), ("timestamp", "0x1"),
                     ("number", hex(w._heights(CLOCK)[-2]))):
            self.closed(h=update(self.h, "finalized", k, v))

    def test_scope(self):
        for sec in (0, w.START - 1, CLOCK + 1, True, str(CLOCK), CLOCK * 1000):
            self.closed(second=sec)
        self.closed(h=update(self.h, "chain", "0x1"))
        for data in (update(self.p, "schema", "another"), update(self.p, "second", CLOCK + 1),
                     update(self.p, "blocks", []), update(self.p, "blocks", 2, 0, label(88))):
            self.closed(p=data)

    def test_packet_roundtrip(self):
        # Optional event timestamps are excluded. Use the header clock.
        self.assertEqual(using(lambda _: None), self.p)

    def test_rpc_mismatch(self):
        for change in (lambda r: r.update(transactionIndex="0x9"),
                       lambda r: r.update(transactionHash=label(902)),
                       lambda r: r.update(logsBloom="0x" + "00" * 256),
                       lambda r: r["logs"][0].update(removed=True),
                       lambda r: r["logs"][1].update(logIndex="0x6"),
                       lambda r: r["logs"][0].update(blockHash=label(300))):
            with self.assertRaises(ValueError):
                using(lambda group: change(group[2][2]))

    def make_small(self, *, fixture=None, raw=None):
        h, p = fixture or sample()
        selected = w.selected(h, second=CLOCK)
        all_groups = json.loads(p)["blocks"]
        groups = [g if n in selected else None for n, g in zip(w._heights(CLOCK), all_groups)]
        if raw is not None:
            raw(groups)
        return h, w._dump(dict(schema="agent-guild/base-authorizations/1", second=CLOCK, blocks=groups))

    def small(self, pair):
        out = w.recover(*pair, second=CLOCK, attempts=[saved()], scope="authorizations")
        self.held(out)
        return out

    def test_both_modes_agree(self):
        for cfg in ({}, {"mode": "canceled"}, {"mode": "routed"}, {"mode": "none"}, {"repeat": True}):
            pair = sample(**cfg)
            reduced = self.small(self.make_small(fixture=pair))
            self.assertEqual(reduced["results"], review(pair)["results"])
            count = 0 if cfg.get("mode") == "none" else (2 if "repeat" in cfg else 1)
            self.assertEqual(len(reduced["checked_receipt_roots"]), count)

    def test_no_silent_downgrade(self):
        h, p = self.make_small()
        self.closed(h=h, p=p)
        self.assertEqual(self.small((self.h, self.p))["status"], "unknown")
        self.assertEqual(self.small((h, update(p, "blocks", 2, None)))["status"], "unknown")
        self.assertEqual(self.small((h, update(p, "blocks", 2, 1, 1, 2, 0)))["status"], "unknown")

    def test_false_positive_requires_receipts(self):
        # Same header bloom can contain the asset and topic in unrelated events.
        rows = original()
        rows[2][-1][4][0][0] = party(532)
        pair = assemble(rows)
        partial = self.make_small(fixture=pair)
        out = self.small(partial)
        self.assertEqual(out["checked_receipt_roots"], [w._heights(CLOCK)[2]])
        self.assertEqual(out["results"][0]["status"], "unknown")
        self.assertEqual(self.small((partial[0], update(partial[1], "blocks", 2, None)))["status"], "unknown")

    def test_skip_requires_trusted_bloom(self):
        # A receipt root alone cannot authenticate a supplied negative header mask.
        h, p = self.make_small()
        bad = update(h, "blocks", 2, "logsBloom", "0x" + "00" * 256)
        self.closed(h=bad)
        self.assertEqual(self.small((bad, p))["status"], "unknown")
        spoof = self.small((bad, update(p, "blocks", 2, None)))
        self.assertEqual(spoof["checked_receipt_roots"], [])
        self.assertEqual(spoof["results"][0]["status"], "unknown")

    def test_compact_collector(self):
        h, p = self.make_small()
        chosen = set(w.selected(h, second=CLOCK))
        compact = using(lambda group: group.__setitem__(
            slice(None), [b if n in chosen else None for n, b in zip(w._heights(CLOCK), group)]),
            scope="authorizations")
        self.assertEqual(compact, p)
        self.assertEqual(self.small((h, compact))["receipt_count"], 3)
        with self.assertRaises(ValueError):
            w.make_packet(CLOCK, [None] * 5, scope="unknown")

    def test_unrelated_topic_bits(self):
        rows = original()
        for x in rows[2][-1][4]:
            x[0] = party(1007)
        pair = assemble(rows)
        out = self.small(self.make_small(fixture=pair))
        self.assertEqual(out["checked_receipt_roots"], [])
        self.assertEqual(out["unique_transfers"], 0)
        self.assertEqual(out["results"][0]["status"], "unknown")

    def test_rlp_index_transition(self):
        # Independent fixed shape for 0..128. 0 is 0x80 and 128 is 0x8180.
        rows = [bytes([i]) * 300 for i in range(129)]
        def digest(parts):
            return keccak(rlp.encode(parts))
        leaves = [digest([b"\x20", r]) for r in rows]
        outer = [b""] * 17
        for i in range(8):
            branch = leaves[i * 16:(i + 1) * 16] + [b""]
            if i == 0:
                branch[0] = b""
            outer[i] = digest(branch)
        outer[8] = digest([leaves[0], digest([b"\x20\x80", rows[128]])] + [b""] * 15)
        self.assertEqual(w._root(rows), digest(outer))

    def test_known_empty_root_and_paths(self):
        self.assertEqual(w._root([]).hex(),
                         "56e81f171bcc55a6ff8345e692c0f86e5b48e01b996cadc001622fb5e363b421")
        self.assertEqual(w._path((1, 2, 3), False), b"\x11\x23")
        self.assertEqual(w._path((1, 2), True), b"\x20\x12")


if __name__ == "__main__":
    main()
