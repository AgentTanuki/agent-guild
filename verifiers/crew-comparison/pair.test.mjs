import { test } from "node:test";
import { strict as assert } from "node:assert";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { compare, USDC, TRANSFER } from "./compare.mjs";
import { prepare, open, comparePair } from "./pair.mjs";

const word = n => "0x" + n.toString(16).padStart(64, "0");
const payer = "0x" + "3".repeat(40);
const block = n => ({ number: "0x" + n.toString(16), hash: word(n + 100) });
const vector = JSON.parse(readFileSync(new URL("./pair.vector.json", import.meta.url), "utf8"));
const job = { order: "1".repeat(64), terms: "2".repeat(64), worker: "3".repeat(64),
  verifier: "4".repeat(64), startsAt: 11, freezeAt: 20, closeAt: 30,
  chainId: "0x2105", token: USDC, payer, first: block(2), last: block(5) };

function observation() {
  const tx = { blockNumber: "0x3", blockHash: word(103), transactionHash: word(333),
    transactionIndex: "0x2" };
  const log = { ...tx, logIndex: "0x7", removed: false, address: USDC,
    topics: [TRANSFER, "0x"+"0".repeat(24)+payer.slice(2), word(5)], data: word(7000) };
  return { chainId: job.chainId, token: job.token, payer, first: block(2), last: block(5),
    finalized: block(6), receipts: [{ ...tx, status: "0x1", logs: [log] }] };
}
function exchange(a=observation(), b=observation()) {
  const left = prepare(job, "worker", a);
  const right = prepare(job, "verifier", b);
  const log = [{ role: "worker", at: 11, commitment: left.commitment },
    { role: "verifier", at: 19, commitment: right.commitment }];
  // No retained closures. Caller can load these records in another process.
  const local = JSON.parse(JSON.stringify([left.privateRecord(), right.privateRecord()]));
  const first = open(job, log, local[1], 20), second = open(job, log, local[0], 29);
  const events = [...log, { ...first, at: 20 }, { ...second, at: 29 }];
  return { log, events, views: { worker: a, verifier: b }, local };
}

test("separate the two claims from independent checks of actual inputs", () => {
  const { events, views } = exchange();
  assert.deepEqual(comparePair(job, events), { status: "same claimed digest", authorized_actions: [] });
  assert.deepEqual(comparePair(job, events, views), { status: "same supplied rows", authorized_actions: [] });
  views.verifier.receipts[0].logs[0].data = word(5000);
  assert.equal(comparePair(job, events, views).reason, "observation differs");
  views.worker = views.verifier; // Two new identical inputs both differ from what was frozen.
  assert.equal(comparePair(job, events, views).reason, "observation differs");
});

test("even a single change of block position changes the frozen result", () => {
  const other = observation();
  other.receipts[0].logs[0].logIndex = "0x0";
  const { events, views } = exchange(observation(), other);
  assert.equal(comparePair(job, events, views).reason, "different row digests");
});

test("matching CSV and scoped rows can hide different transaction positions", () => {
  const b = observation();
  const r = b.receipts[0];
  r.transactionIndex = r.logs[0].transactionIndex = "0x1";
  assert.equal(compare(observation(),b).status,"same supplied rows");
  const { events, views } = exchange(observation(), b);
  assert.equal(comparePair(job,events).reason,"different row digests");
  assert.equal(comparePair(job,events,views).status,"hold");
});

test("shuffling the receipt files or using a newer finality tip does not change the result", () => {
  const a = observation(), extra = structuredClone(a.receipts[0]);
  for (const field of [extra,...extra.logs]) {
    field.transactionHash=word(999);
    field.transactionIndex="0x4";
  }
  extra.logs[0].logIndex="0x9";
  a.receipts.push(extra);
  const b = structuredClone(a);
  b.receipts.reverse();
  b.finalized=block(9);
  const { events, views } = exchange(a,b);
  assert.equal(comparePair(job,events,views).status,"same supplied rows");
});

test("fresh salts, public serialization omits even the digest and the count", () => {
  const seen = new Set();
  for (let i=0; i<64; i++) {
    const a = prepare(job, "worker", observation());
    const { salt, rows } = a.privateRecord();
    assert.deepEqual(JSON.parse(JSON.stringify(a)), { commitment: a.commitment });
    assert.equal([a.commitment, salt, rows].every(x=>/^[a-f0-9]{64}$/.test(x)), true);
    seen.add(a.commitment);
    seen.add(salt);
  }
  assert.equal(seen.size, 128);
});

test("disclosure needs both prior commitments including one's own, inside the second period", () => {
  const { log, local } = exchange();
  for (const broken of [[], [log[0]], [...log, log[0]], [log[0], log[0]], log.toReversed(),
    [{ ...log[0], commitment: log[1].commitment }, log[1]],
    [{ ...log[0], commitment: "1".repeat(64) }, log[1]]]) {
    assert.throws(()=>open(job, broken, local[0], 20));
  }
  for (const now of [19, 19.5, 30, 31, "20", null, NaN, Infinity]) {
    assert.throws(()=>open(job, log, local[0], now));
  }
  for (const at of [20,29]) assert.ok(open(job, log, local[0], at).pair);
  for (const change of [{ role:"verifier" }, { rows:"1".repeat(64) }, { salt:"a".repeat(64) }]) {
    assert.throws(()=>open(job, log, { ...local[0], ...change }, 20));
  }
});

test("both role orders work, including tied clock seconds", () => {
  const { events } = exchange();
  const x = events.map((e,i)=>({ ...e, at:i<2?15:24 }));
  for (const [a,b] of [[0,1], [1,0]]) for (const [c,d] of [[2,3], [3,2]]) {
    assert.equal(comparePair(job,[x[a],x[b],x[c],x[d]]).status, "same claimed digest");
  }
});

for (const [name, alter] of Object.entries({
  "new assignment": a=>a.order="a".repeat(64), "new terms": a=>a.terms="5".repeat(64),
  "same participant": a=>a.worker=a.verifier, "different participant": a=>a.verifier="5".repeat(64),
  "seat swap": a=>[a.worker,a.verifier]=[a.verifier,a.worker],
  "new start": a=>a.startsAt=10, "new freeze": a=>a.freezeAt=21,
  "new end": a=>a.closeAt=31, "new buyer": a=>a.payer="0x"+"1".repeat(40),
  "new lower height": a=>a.first.number="0x1", "new lower block": a=>a.first.hash=word(444),
  "new upper height": a=>a.last.number="0x6", "new upper block": a=>a.last.hash=word(666),
  "asset": a=>a.token=payer, "chain": a=>a.chainId="0x1",
  "scope extension": a=>a.change=true,
})) {
  test("old opening cannot follow a " + name, () => {
    const { log, local, events } = exchange();
    const x = structuredClone(job);
    alter(x);
    assert.throws(()=>open(x, log, local[1], 25));
    assert.equal(comparePair(x, events).status,"hold");
  });
}

for (const [name, alter] of Object.entries({
  "missing": e=>e.pop(), "duplicate": e=>e.push(e[1]),
  "unknown role": e=>e[1].role="buyer", "twice": e=>e[2].role="worker",
  "early commit": e=>e[0].at=10, "late commit": e=>e[1].at=20,
  "early disclosure": e=>e[2].at=19, "late disclosure": e=>e[3].at=30,
  "order": e=>e.reverse(), "interleaved": e=>[e[1],e[2]]=[e[2],e[1]],
  "copy digest": e=>e[0].commitment=e[1].commitment, "pair": e=>e[2].pair="1".repeat(64),
  "other opening": e=>e[2]=exchange().events[2], "same salt": e=>e[2].salt=e[3].salt,
  "trailing field": e=>e[2].payer=payer, "corrupt answer": e=>e[2].rows="8".repeat(64),
  "trailing newline": e=>e[2].salt+="\n", "missing declared time": e=>delete e[0].at,
})) {
  test("hold on " + name, () => {
    const { events } = exchange();
    alter(events);
    const x = comparePair(job,events);
    assert.equal(x.status,"hold");
    assert.deepEqual(x.authorized_actions,[]);
  });
}

test("the input must be for this exact window", () => {
  assert.throws(()=>prepare(job, "reviewer", observation()));
  for (const change of [{ last: block(4) }, { payer: "0x"+"5".repeat(40) },
    { receipts:[] }, { finalized:block(4) }, { first: block(1) }, { chainId:"0x1" }]) {
    assert.throws(()=>prepare(job,"worker",{ ...observation(), ...change }));
  }
  for (const change of [{ freezeAt: 30 }, { closeAt: 0 }, { startsAt: null },
    { terms:"a".repeat(63) }, { order:"0".repeat(64) }, { last:{...block(5),number:"0x05"} }]) {
    assert.throws(()=>prepare({ ...job, ...change }, "worker", observation()));
  }
});

test("a common omission remains possible", () => {
  const { events, views } = exchange();
  const a = observation(), extra = structuredClone(a.receipts[0]);
  for (const p of [extra,...extra.logs]) {
    p.transactionHash = word(99);
    p.transactionIndex = "0x3";
  }
  extra.logs[0].logIndex = "0x9";
  a.receipts.push(extra);
  assert.equal(comparePair(job,events,views).status,"same supplied rows");
  assert.equal(compare(a,views.worker).row,2);
});

test("the Python fixture opens in Node and matches independently rebuilt records", () => {
  const views = { worker: observation(), verifier: observation() };
  const local = compare(views.worker, views.verifier);
  assert.equal(local.sha256, vector.csv_sha256);
  assert.equal(local.scoped, vector.scoped);
  assert.equal(comparePair(job,vector.events,views).status,"same supplied rows");
  for (const {role, pair, salt, rows, at} of vector.events.slice(2)) {
    assert.deepEqual(open(job,vector.events.slice(0,2),{role,salt,rows},at), {role,pair,salt,rows});
  }
});

test("a known reuse of a salt holds even when both digests verify", () => {
  const events = structuredClone(vector.events);
  const hash = parts => createHash("sha256").update(JSON.stringify(parts)).digest("hex");
  const {rows, salt} = events[2], key = vector.job_digest;
  events[3].salt=salt;
  events[0].commitment=hash(["agent-guild/pair/2/commit",key,"worker",salt,rows]);
  events[2].pair=events[3].pair=hash(["agent-guild/pair/2/both",key,
    events[0].commitment,events[1].commitment]);
  assert.equal(comparePair(job,events).status,"hold");
});
