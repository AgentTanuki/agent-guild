// A local comparison of two supplied observations. No RPC, signer or wallet.
import { createHash } from "node:crypto";

export const USDC = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913";
export const TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef";
const CSV = "tx_hash,log_index,from,to,amount_raw";
const DIGEST = text => createHash("sha256").update(text, "utf8").digest("hex");
const MAX = 200;

function need(value, reason) {
  if (!value) throw new Error(reason);
}
function hex(value, width) {
  need(typeof value === "string" && value.length === 2 + width && /^0x[a-f0-9]+$/.test(value), "hex");
  return value;
}
function number(value) {
  need(typeof value === "string" && value.length <= 16 && /^0x(?:0|[1-9a-f][0-9a-f]*)$/.test(value)
    && Number.isSafeInteger(Number(value)), "integer");
  return Number(value);
}
function address(word) {
  need(hex(word, 64).slice(2, 26) === "0".repeat(24), "address");
  return "0x" + word.slice(26);
}
function header(block) {
  return [number(block.number), hex(block.hash, 64)];
}
function scope(view) {
  const { chainId, token, payer, first, last, finalized } = view;
  need(chainId === "0x2105" && token === USDC, "network or asset");
  hex(payer, 40);
  const [lo, a] = header(first), [hi, b] = header(last), [n, tip] = header(finalized);
  need(lo <= hi && ((lo === hi) === (a === b)), "range");
  need(n >= hi && (n === hi ? tip === b : tip !== b && tip !== a), "finality");
  return [chainId, token, payer, lo, a, hi, b];
}

// Every position is measured from the start of the block, including topics
// outside this filter. Use the node's index, never an array offset.
function collect(view, range) {
  const [, , payer, lo, a, hi, b] = range;
  const { receipts } = view;
  need(Array.isArray(receipts) && receipts.length > 0 && receipts.length <= MAX, "receipt limit");
  const hashes = new Map([[lo, a], [hi, b]]);
  const heights = new Map([[a, lo], [b, hi]]);
  const txs = new Set(), offsets = new Set(), logs = new Set();
  const rows = [], spans = [];
  for (const r of receipts) {
    need(r.status === "0x1", "receipt status");
    const tx = hex(r.transactionHash, 64);
    const n = number(r.blockNumber), hash = hex(r.blockHash, 64);
    need(n >= lo && n <= hi, "outside window");
    need((!hashes.has(n) || hashes.get(n) === hash)
      && (!heights.has(hash) || heights.get(hash) === n), "block conflict");
    hashes.set(n, hash);
    heights.set(hash, n);
    const offset = n + "/" + number(r.transactionIndex);
    need(!txs.has(tx) && !offsets.has(offset), "duplicate receipt");
    txs.add(tx);
    offsets.add(offset);
    need(Array.isArray(r.logs) && r.logs.length > 0 && logs.size + r.logs.length <= 8192, "log limit");
    const before = rows.length;
    let prior = -1;
    for (const log of r.logs) {
      need(log.removed === false && ["transactionHash", "transactionIndex", "blockNumber", "blockHash"]
        .every(k => log[k] === r[k]), "log identity");
      const i = number(log.logIndex);
      const id = n + "/" + i;
      need(!logs.has(id) && (prior === -1 || prior + 1 === i), "log order");
      logs.add(id);
      prior = i;
      need(Array.isArray(log.topics), "topics");
      if (hex(log.address, 40) !== USDC || log.topics[0] !== TRANSFER) continue;
      need(log.topics.length === 3, "Transfer topics");
      const from = address(log.topics[1]), to = address(log.topics[2]);
      const raw = BigInt(hex(log.data, 64)).toString();
      if (from !== payer) continue;
      rows.push([n, i, tx, hash, from, to, raw]);
      need(rows.length <= MAX, "row limit");
    }
    need(before < rows.length, "unmatched receipt");
    spans.push([n, number(r.transactionIndex), prior + 1 - r.logs.length, prior]);
  }
  spans.sort(([n, i], [m, j]) => n - m || i - j);
  for (let k = 1; k < spans.length; k++) {
    const [n, , , end] = spans[k - 1], [m, , start] = spans[k];
    need(n !== m || end < start, "transaction order");
  }
  return rows.sort(([n, i], [m, j]) => n - m || i - j);
}

function observation(view) {
  const range = scope(view);
  const rows = collect(view, range);
  const csv = [CSV, ...rows.map(([, i, tx, , from, to, value]) =>
    [tx, i, from, to, value].join(","))].join("\n");
  const digest = {
    count: rows.length, bytes: Buffer.byteLength(csv), sha256: DIGEST(csv),
    scoped: DIGEST(JSON.stringify(["base-usdc-rows-v1", range, rows])),
  };
  return { range, rows, digest };
}

function location(row) {
  if (!row) return null;
  const [block, log_index, tx_hash, block_hash] = row;
  return { block, log_index, tx_hash, block_hash };
}

// No "pay" outcome. Matching supplied snapshots cannot prove a complete scan.
export function compare(left, right) {
  let a, b;
  try { a = observation(left); } catch { return { status: "hold", reason: "left observation" }; }
  try { b = observation(right); } catch { return { status: "hold", reason: "right observation" }; }
  if (JSON.stringify(a.range) !== JSON.stringify(b.range)) {
    return { status: "hold", reason: "different windows or senders" };
  }
  for (let i = 0; i < Math.max(a.rows.length, b.rows.length); i++) {
    if (JSON.stringify(a.rows[i]) !== JSON.stringify(b.rows[i])) {
      return { status: "hold", reason: "first different row", row: i + 1,
        left: location(a.rows[i]), right: location(b.rows[i]) };
    }
  }
  return { status: "same supplied rows", ...a.digest };
}

// Optional third observation for a list both seats may have copied. Independent
// collection, authenticated transport and untruncated replies are caller duties.
const PAGE_LIMIT = 4096;
function fields(object, names) {
  need(object && typeof object === "object" && !Array.isArray(object)
    && Object.keys(object).length === names.length
    && names.every(k => Object.hasOwn(object, k)), "unexpected fields");
}

function filterFor(payer, lo, hi) {
  return { address: USDC, topics: [TRANSFER, "0x" + "0".repeat(24) + payer.slice(2)],
    fromBlock: "0x"+lo.toString(16), toBlock: "0x"+hi.toString(16) };
}

// Produces local JSON only. No HTTP client, endpoint, signer or payment code.
export function plan(view, blocks) {
  const [, , payer, lo, , hi] = scope(view);
  need(Number.isSafeInteger(blocks) && blocks > 0 && blocks <= 50000
    && hi < Number.MAX_SAFE_INTEGER && hi - lo < PAGE_LIMIT * blocks, "page limit");
  const messages = [];
  for (let n = lo; n <= hi; n += blocks) {
    messages.push({ jsonrpc: "2.0", method: "eth_getLogs", id: n,
      params: [filterFor(payer, n, Math.min(hi, n + blocks - 1))] });
  }
  return messages;
}

function enumerate(scan, range) {
  const [, , payer, lo, , hi] = range;
  need(hi < Number.MAX_SAFE_INTEGER, "range too large");
  const { pages } = scan;
  need(Array.isArray(pages) && pages.length > 0 && pages.length <= PAGE_LIMIT, "page count");
  let next = lo;
  const rows = [], positions = new Set();
  for (const page of pages) {
    fields(page, ["request", "response"]);
    const { request: q, response: r } = page;
    fields(q, ["jsonrpc", "id", "method", "params"]);
    fields(r, ["jsonrpc", "id", "result"]);
    need(q.jsonrpc === "2.0" && r.jsonrpc === "2.0" && q.method === "eth_getLogs"
      && q.id === next && r.id === next && Array.isArray(q.params) && q.params.length === 1
      && Array.isArray(r.result) && rows.length + r.result.length <= MAX, "page protocol");
    const f = q.params[0];
    fields(f, ["address", "topics", "fromBlock", "toBlock"]);
    const start = number(f.fromBlock), end = number(f.toBlock);
    need(start === next && start <= end && end <= hi && end - start < 50000, "page range");
    const expected = filterFor(payer, start, end);
    need(f.address === expected.address && Array.isArray(f.topics) && f.topics.length === 2
      && f.topics[0] === expected.topics[0] && f.topics[1] === expected.topics[1], "page filter");
    for (const log of r.result) {
      const n = number(log.blockNumber), index = number(log.logIndex);
      const position = n + "/" + index;
      need(n >= start && n <= end && log.removed === false && !positions.has(position)
        && log.address === f.address && Array.isArray(log.topics) && log.topics.length === 3
        && log.topics[0] === TRANSFER && log.topics[1] === expected.topics[1], "invalid indexed log");
      positions.add(position);
      rows.push([n, index, hex(log.transactionHash, 64), hex(log.blockHash, 64), payer,
        address(log.topics[2]), BigInt(hex(log.data, 64)).toString(), number(log.transactionIndex)]);
    }
    next = end + 1;
  }
  need(next === hi + 1, "incomplete page range");
  return rows.sort(([n, i], [m, j]) => n - m || i - j);
}

function indexed(view) {
  const result = observation(view);
  const indices = new Map(view.receipts.map(r => [r.transactionHash, number(r.transactionIndex)]));
  result.rows = result.rows.map(row => [...row, indices.get(row[2])]);
  return result;
}

// Three equal answers still cannot rule out a common omission at the source.
export function compareScan(left, right, scan) {
  const base = compare(left, right);
  if (base.status === "hold") return base;
  try {
    const a = indexed(left), b = indexed(right);
    need(JSON.stringify(scope(scan)) === JSON.stringify(a.range), "scan scope");
    const rows = enumerate(scan, a.range);
    for (let i = 0; i < Math.max(a.rows.length, rows.length); i++) {
      if (JSON.stringify(a.rows[i]) !== JSON.stringify(b.rows[i])) {
        return { status: "hold", reason: "transaction index disagreement", row: i + 1 };
      }
      if (JSON.stringify(a.rows[i]) !== JSON.stringify(rows[i])) {
        return { status: "hold", reason: "scan differs", row: i + 1,
          listed: location(a.rows[i]), observed: location(rows[i]) };
      }
    }
    return { ...base, status: "same supplied rows and scan", pages: scan.pages.length,
      proves_completeness: false, authorizes_payment: false, authorizes_retry: false };
  } catch {
    return { status: "hold", reason: "invalid scan" };
  }
}
