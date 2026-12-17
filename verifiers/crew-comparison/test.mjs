import { test } from "node:test";
import { strict as assert } from "node:assert";
import { createHash } from "node:crypto";
import { compare, checkSubmission, USDC, TRANSFER } from "./compare.mjs";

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

const head = "tx_hash,log_index,from,to,amount_raw";
const issue = { status: "hold", reason: "file or commitment" };
const digest = b => createHash("sha256").update(b).digest("hex");
const file = rows => Buffer.from([head, ...rows].join("\n"));
const row = (t, i, x = 4, to = 7, from = 3) => [word(t), i, addr(from), addr(to), x].join(",");
const [a, b, c] = [row(11, 1), row(12, 22), row(13, 25)];
const match = count => ({ status: "matches supplied receipts", count });
function submit(rows, v = sample()) {
  const bytes = file(rows);
  return checkSubmission(v, bytes, digest(bytes));
}
function hold(rows, expected, v) {
  assert.deepEqual(submit(rows, v), { status: "hold", reason: "check submitted rows",
    replays: [], conflicts: [], mismatches: [], unseen: [], outOfOrder: [],
    overLimit: false, missing: 0, ...expected });
}

test("only exact bytes with a matching prior digest reach the reader", () => {
  const data = file([a, b, c]);
  const good = digest(data);
  let called = 0;
  const trap = { get chainId() { called++; throw new Error("stop"); } };
  for (const value of ["", good.toUpperCase(), good + "\n", null, digest(file([b, c]))]) {
    assert.deepEqual(checkSubmission(trap, data, value), issue);
  }
  assert.deepEqual(checkSubmission(trap, file([a]), good), issue);
  assert.deepEqual(checkSubmission(trap, data.toString(), good), issue);
  assert.deepEqual(checkSubmission(trap, new Uint16Array(2), digest(Buffer.alloc(4))), issue);
  assert.equal(called, 0);
  assert.deepEqual(checkSubmission(trap, data, good), { status: "hold", reason: "observation" });
  assert.equal(called, 1);
  assert.deepEqual(checkSubmission(sample(), Uint8Array.from(data), good), match(3));
  assert.deepEqual(submit([a,b,c]), match(3));
});

test("do not repair, trim, reorder or recode a delivered file", () => {
  const text = file([a, b, c]).toString();
  const bad = Buffer.from(text);
  bad[0] |= 0x80;
  for (const bytes of [bad, Buffer.alloc(101000), ...["",head, "\ufeff" + text, text + "\n",
    text.replace(/\n/g, "\r\n"), text.replace(head, head.toUpperCase()), text.replace("0x", "0X"),
    text.replace("0x", "0x0"), text.replace("b,", "B,"), text + ",", text + " ", text + "\0",
    text + "\u2028", text.replace(",1,", ",01,"), text.replace(",1,", ",9007199254740992,"),
    ...["-0", "04", "0x4", "+4", "4.0", "4e0", '"4"', "", 2n ** 256n, "9".repeat(79)]
      .map(x => text.slice(0, -1) + x)].map(s => Buffer.from(s))]) {
    assert.deepEqual(checkSubmission(sample(), bytes, digest(bytes)), issue);
  }
});

test("separate exact replays from differing claims under one event key", () => {
  const other = row(12, 22, 5);
  hold([a,b,c,b], { replays: [4] });
  hold([a,b,b,c,b], { replays: [3,5] });
  hold([a,b,other,c], { conflicts: [[2,3]], mismatches: [3] });
  hold([a,other,b,c], { conflicts: [[2,3]], mismatches: [2] });
  hold([a,other,other,c,b,b], { replays: [3,6], conflicts: [[2,3,5,6]], mismatches: [2,3] });
  hold([a,other,c], { mismatches: [2] });
  hold([a,row(12,22,4,8),c], { mismatches: [2] });
  hold([a,row(12,22,4,7,2),c], { mismatches: [2] });
  hold([a,row(12,22,5),row(12,22,6),c], { conflicts: [[2,3]], mismatches: [2,3] });
  hold([a,b,c,row(11,1,8),row(12,22,5)], { conflicts: [[1,4],[2,5]], mismatches: [4,5] });
});

test("unknown keys, gaps and order are separate findings", () => {
  hold([a,c], { missing: 1 });
  hold([b,a,c], { outOfOrder: [2] });
  hold([c,b,a,c], { outOfOrder: [2,3], replays: [4] });
  hold([a,row(12,1),c], { missing: 1, unseen: [2] });
  hold([a,row(19,1),row(19,1),row(19,1,7),c], { missing: 1, unseen: [2,3,4],
    replays: [3], conflicts: [[2,3,4]] });
  hold([a,a,a], { missing: 2, replays: [2,3] });
});

test("two real events can have the same other four columns", () => {
  const v = sample(), r = v.receipts[1];
  r.logs.push({ ...r.logs[1], logIndex: hex(23) });
  const added = row(12,23);
  assert.deepEqual(submit([a,b,added,c], v), match(4));
  hold([a,b,c], { missing: 1 }, v);
  hold([a,b,b,c], { missing: 1, replays: [3] }, v);
  hold([a,b,added,added,c], { replays: [4] }, v);
});

test("maximum amount, safe index, zero and self-transfer stay exact", () => {
  const v = sample(), n = Number.MAX_SAFE_INTEGER, u = 2n ** 256n - 1n;
  const r = v.receipts[0], l = r.logs[1];
  r.logs = [{ ...l, logIndex: hex(n), data: word(u) }];
  assert.deepEqual(submit([row(11,n,u),b,c], v), match(3));
  hold([row(11,n,u-1n),b,c], { mismatches: [1] }, v);
  r.logs[0] = { ...l, logIndex: hex(0), data: word(0), topics: [TRANSFER,word(3),word(3)] };
  assert.deepEqual(submit([row(11,0,0,3),b,c], v), match(3));
});

test("diagnose up to two copies of a full 200 row delivery", () => {
  const v = { ...sample(), last: block(200), finalized: block(201),
    receipts: Array.from({ length: 200 }, (_, i) => receipt(i + 1, 0, 11 + i, 0)) };
  const rows = v.receipts.map((r,i) => row(11+i,1));
  assert.deepEqual(submit(rows, v), match(200));
  hold([...rows,rows[0]], { overLimit: true, replays: [201] }, v);
  hold([...rows,...rows], { overLimit: true, replays: rows.map((_,i) => i+201) }, v);
  assert.deepEqual(submit([...rows,...rows,rows[0]], v), issue);
  v.receipts.push(v.receipts[0]);
  assert.deepEqual(submit(rows, v), { status: "hold", reason: "observation" });
});
