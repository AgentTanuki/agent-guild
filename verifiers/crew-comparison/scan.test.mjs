import { test } from "node:test";
import { strict as assert } from "node:assert";
import { compare, compareScan, plan, USDC, TRANSFER } from "./compare.mjs";

const hex = n => "0x"+n.toString(16);
const word = n => "0x"+n.toString(16).padStart(64, "0");
const block = n => ({ number: hex(n), hash: word(n+10000) });

function fixture(size = 200) {
  const receipts = [];
  for (let i = 0; i < size; i++) {
    const n = 10 + Math.floor(i/4)*10;
    const p = { blockNumber: hex(n), blockHash: block(n).hash,
      transactionIndex: hex(i%4 + 1), transactionHash: word(i+1) };
    const event = { ...p, removed: false, address: USDC, data: word(1000000 + i),
      topics: [TRANSFER, word(1), word(3+i)], logIndex: hex(100 + i%4) };
    receipts.push({ ...p, status: "0x1", logs: [event] });
  }
  return { chainId: "0x2105", token: USDC, payer: "0x"+word(1).slice(-40),
    first: block(9), last: block(520), finalized: block(530), receipts };
}

function scan(view, blocks = 12) {
  const { receipts, ...pinned } = structuredClone(view);
  const pages = plan(pinned, blocks).map(request => {
    const { fromBlock: lo, toBlock: hi } = request.params[0];
    const result = receipts.filter(x => +x.blockNumber >= +lo && +x.blockNumber <= +hi)
      .flatMap(x => x.logs).reverse();
    return { request, response: { id: request.id, jsonrpc: "2.0", result } };
  });
  return { ...pinned, pages };
}

test("200 replies in any order within each page, independent page boundaries", () => {
  const a = fixture(), b = structuredClone(a);
  b.receipts.reverse();
  const c = compare(a, b);
  for (const n of [1, 2, 5, 8, 13, 14, 31, 512, 50000]) {
    const r = compareScan(a, b, scan(a, n));
    assert.equal(r.status, "same supplied rows and scan");
    assert.equal(r.count, 200);
    assert.equal(r.scoped, c.scoped);
    assert.equal(r.pages, Math.ceil(512/n));
    for (const field of ["authorizes_payment", "authorizes_retry", "proves_completeness"]) {
      assert.equal(r[field], false);
    }
  }
});

test("every shared omission passes a two-seat comparison and fails against a full scan", () => {
  const a = fixture(), full = scan(a);
  for (let index = 0; index < 200; index++) {
    const removed = { ...a, receipts: a.receipts.filter((_, i) => i !== index) };
    assert.equal(compare(removed, removed).count, 199);
    const r = compareScan(removed, removed, full);
    assert.equal(r.status, "hold");
    assert.equal(r.reason, "scan differs");
    assert.equal(r.row, index + 1);
    assert.equal(r.observed.tx_hash, a.receipts[index].transactionHash);
  }
});

test("blind spot when the upstream source also drops the row", () => {
  const a = fixture(), c = scan(a);
  const b = { ...a, receipts: a.receipts.slice(1) };
  c.pages[0].response.result = c.pages[0].response.result.filter(x => x.transactionHash !== word(1));
  const r = compareScan(b, b, c);
  assert.equal(r.count, 199);
  assert.equal(r.proves_completeness, false);
});

test("even an empty page counts", () => {
  const a = fixture(3), c = scan(a, 27);
  for (let i = 0; i < c.pages.length; i++) {
    const omitted = c.pages.filter((_, n) => n !== i);
    const duplicate = [...c.pages.slice(0, i+1), c.pages[i], ...c.pages.slice(i+1)];
    for (const pages of [omitted, duplicate]) {
      assert.equal(compareScan(a, a, { ...c, pages }).status, "hold");
    }
  }
});

test("unbounded, fractional, wrong chain, missing or too many pages", () => {
  const a = fixture(2);
  for (const n of [undefined, -1, 0, true, 1.1, 50001, "1", Infinity]) {
    assert.throws(() => plan(a, n));
  }
  assert.throws(() => plan({ ...a, last: block(4105), finalized: block(4300) }, 1));
  assert.throws(() => plan({ ...a, chainId: "0x1" }, 1));
  for (const bad of [null, {}, [], { ...scan(a), pages: Array(4097).fill({}) }]) {
    assert.equal(compareScan(a, a, bad).status, "hold");
  }
});

test("wrong page, id, filter, error, gap, version, sender or chain", () => {
  const a = fixture(3);
  const change = [
    s => s.pages.reverse(), s => s.pages[0].request.id++, s => s.pages[0].response.id--,
    s => s.pages[0].response.error = { code: -32000 }, s => s.pages[0].request.method = "eth_call",
    s => s.pages[0].response.jsonrpc = "1.0", s => delete s.pages[0].response.result,
    s => s.pages[0].request.params[0].topics.push(word(3)),
    s => s.pages[0].request.params[0].topics[1] = word(2),
    s => s.pages[0].request.params[0].topics[0] = [TRANSFER],
    s => s.pages[0].request.params[0].address = a.payer,
    s => s.pages[0].request.params[0].toBlock = "0xa",
    s => s.pages[0].request.params[0].fromBlock = "0x8",
    s => s.pages[0].request.params[0].extra = true,
    s => s.pages.at(-1).request.params[0].toBlock = hex(519),
    s => s.finalized = block(500), s => s.token = a.payer, s => s.payer = USDC,
    s => s.first.hash = word(5), s => s.last.number = "0x209", s => s.chainId = "0x1",
  ];
  for (const mutate of change) {
    const c = scan(a);
    mutate(c);
    assert.equal(compareScan(a, a, c).status, "hold");
  }
});

test("receipt positions still cannot substitute for block indices", () => {
  const a = fixture(2), b = structuredClone(a), c = scan(a);
  b.receipts[0].logs[0].transactionIndex = b.receipts[0].transactionIndex = "0x0";
  assert.equal(compare(a, b).count, 2);
  assert.equal(compareScan(a, b, c).reason, "transaction index disagreement");
  for (const mutate of [x => x.removed = true, x => x.logIndex = "0x0", x => x.data = word(91),
    x => x.blockHash = word(131), x => x.transactionHash = word(191), x => x.blockNumber = "0x100",
    x => x.address = a.payer, x => x.topics[1] = word(9), x => x.topics[2] = word(0)]) {
    const d = structuredClone(c);
    mutate(d.pages[0].response.result[0]);
    assert.equal(compareScan(a, a, d).status, "hold");
  }
});

test("many transfers in one transaction count as distinct rows", () => {
  const a = fixture(1);
  const first = a.receipts[0].logs[0];
  a.receipts[0].logs = Array.from({ length: 200 }, (_, i) => ({ ...first, logIndex: hex(i+100) }));
  assert.equal(compareScan(a, a, scan(a)).count, 200);
  a.receipts[0].logs.push({ ...first, logIndex: hex(300) });
  assert.equal(compareScan(a, a, scan(a)).status, "hold");
});

test("finalized header cannot reuse an earlier boundary hash at a later height", () => {
  const a = fixture(1);
  for (const from of [a.first, a.last]) {
    const c = scan(a);
    c.finalized.hash = from.hash;
    assert.equal(compareScan(a, a, c).status, "hold");
  }
});
