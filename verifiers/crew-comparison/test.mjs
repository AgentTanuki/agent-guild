import { test } from "node:test";
import { strict as assert } from "node:assert";
import { createHash } from "node:crypto";
import { compare, USDC, TRANSFER } from "./compare.mjs";

const hex = n => "0x" + n.toString(16);
const word = n => "0x" + n.toString(16).padStart(64, "0");
const addr = n => "0x" + n.toString(16).padStart(40, "0");
const block = n => ({ number: hex(n), hash: word(777 + n) });
function receipt(n, ix, tx, first) {
  const place = { blockNumber: hex(n), blockHash: block(n).hash,
    transactionIndex: hex(ix), transactionHash: word(tx) };
  const base = { ...place, removed: false, address: USDC };
  const a = { ...base, logIndex: hex(first), topics: [], data: "0x" };
  const b = { ...base, logIndex: hex(first + 1), topics: [TRANSFER, word(3), word(7)], data: word(4) };
  return { ...place, status: "0x1", logs: [a, b] };
}
function sample() {
  return { chainId: "0x2105", token: USDC, payer: addr(3), first: block(1), last: block(4),
    finalized: block(5), receipts: [receipt(1, 0, 11, 0), receipt(2, 1, 12, 21), receipt(2, 3, 13, 24)] };
}

test("block indices, exact amounts, sorting, LF and header", () => {
  const a = sample();
  a.receipts[1].logs[1].data = word(2n ** 256n - 1n);
  a.receipts[0].logs.shift();
  a.receipts[0].logs[0].logIndex = "0x0";
  const b = structuredClone(a);
  b.receipts.reverse();
  b.finalized = block(8);
  const expected = ["tx_hash,log_index,from,to,amount_raw",
    [word(11), 0, addr(3), addr(7), 4].join(","),
    [word(12), 22, addr(3), addr(7), 2n ** 256n - 1n].join(","),
    [word(13), 25, addr(3), addr(7), 4].join(",")].join("\n");
  const r = compare(a, b);
  assert.equal(r.status, "same supplied rows");
  assert.equal(r.bytes, expected.length);
  assert.equal(r.sha256, createHash("sha256").update(expected).digest("hex"));
  assert.equal(r.count, 3);
  assert.equal(r.scoped, compare(b, a).scoped);
});

test("index change, first affected row and missing tail", () => {
  const a = sample(), b = sample();
  b.receipts[1] = receipt(2, 1, 12, 22);
  const changed = compare(a, b);
  assert.equal(changed.status, "hold");
  assert.equal(changed.row, 2);
  assert.equal(changed.left.log_index, 22);
  assert.equal(changed.right.log_index, 23);
  b.receipts[1] = a.receipts[1];
  b.receipts.pop();
  assert.equal(compare(a, b).row, 3);
  assert.equal(compare(a, b).right, null);
});

test("unchanged CSV under changed scope or interior block hash", () => {
  const a = sample(), b = sample();
  b.last = block(5);
  assert.equal(compare(a, a).sha256, compare(b, b).sha256);
  assert.notEqual(compare(a, a).scoped, compare(b, b).scoped);
  assert.equal(compare(a, b).reason, "different windows or senders");
  b.last = block(4);
  for (const r of b.receipts.slice(1)) {
    r.blockHash = word(999);
    for (const l of r.logs) l.blockHash = word(999);
  }
  assert.equal(compare(a, a).sha256, compare(b, b).sha256);
  assert.notEqual(compare(a, a).scoped, compare(b, b).scoped);
  assert.equal(compare(a, b).row, 2);
});

test("two equal transfers in one transaction stay separate, including self and zero", () => {
  const a = sample(), r = a.receipts[0];
  const l = r.logs[1];
  l.topics[2] = word(3);
  l.data = word(0);
  r.logs.push({ ...l, logIndex: "0x2" });
  assert.equal(compare(a, structuredClone(a)).count, 4);
});

test("two hundred rows, every omission and a repeated receipt", () => {
  const a = { ...sample(), last: block(200), finalized: block(201),
    receipts: Array.from({ length: 200 }, (_, i) => receipt(i + 1, 0, 1011 + i, 0)) };
  assert.equal(compare(a, a).count, 200);
  for (let i = 0; i < 200; i++) {
    const b = { ...a, receipts: a.receipts.filter((_, j) => i !== j) };
    assert.equal(compare(b, a).row, i + 1);
  }
  a.receipts.push(a.receipts[0]);
  assert.equal(compare(a, a).status, "hold");
});

for (const [label, mutate] of Object.entries({
  chain: a => a.chainId = "0x1",
  token: a => a.token = addr(2),
  payer: a => a.payer = addr(2),
  reverted: (a, r) => r.status = "0x0",
  pending: a => a.finalized = block(3),
  finalConflict: a => a.finalized = { ...block(4), hash: word(8) },
  missingRange: a => delete a.first,
  boundary: a => a.first.hash = word(8),
  empty: a => a.receipts = [],
  duplicate: a => a.receipts.push(a.receipts[1]),
  repeatedTx: a => a.receipts[2] = receipt(2, 3, 12, 24),
  sameOffset: a => a.receipts[2] = receipt(2, 1, 28, 24),
  overlap: a => a.receipts[2] = receipt(2, 3, 13, 22),
  txOrder: a => a.receipts[2] = receipt(2, 3, 13, 17),
  outside: a => a.receipts[2] = receipt(9, 3, 14, 0),
  removed: (a, r, l) => l.removed = true,
  mixed: (a, r, l) => l.blockHash = word(100),
  differentTx: (a, r, l) => l.transactionHash = word(13),
  missingLog: (a, r, l) => l.logIndex = "0x18",
  wrongPayment: (a, r, l) => l.address = addr(5),
  topic: (a, r, l) => l.topics.push(word(0)),
  padding: (a, r, l) => l.topics[2] = word(2n ** 160n),
  amount: (a, r, l) => l.data = "0x01",
  reversed: (a, r) => r.logs.reverse(),
  leadingZero: (a, r, l) => l.logIndex = "0x016",
  largeIndex: (a, r, l) => l.logIndex = "0x20000000000000",
  huge: (a, r, l) => r.logs = Array(8193).fill(l),
  rowLimit: (a, r, l) => {
    a.receipts = [r];
    r.logs = Array.from({ length: 201 }, (_, i) => ({ ...l, logIndex: hex(i) }));
  },
})) test("hold on " + label, () => {
  const a = sample(), r = a.receipts[1];
  mutate(a, r, r.logs[1]);
  assert.equal(compare(a, a).reason, "left observation");
  assert.equal(compare(sample(), a).reason, "right observation");
});
