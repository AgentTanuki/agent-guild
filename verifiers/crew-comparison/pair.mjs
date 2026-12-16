// Two reviewers, one pre-agreed public transfer window. Local data only.
import { createHash, randomBytes } from "node:crypto";
import { compare, USDC } from "./compare.mjs";

const ROLES = ["worker", "verifier"];
const sha = parts => createHash("sha256").update(JSON.stringify(parts), "utf8").digest("hex");
const hold = reason => ({ status: "hold", reason, authorized_actions: [] });
function need(x) {
  if (!x) throw new Error("hold");
}
function fields(value, keys) {
  need(value && typeof value === "object" && !Array.isArray(value) &&
       Object.keys(value).length === keys.length && keys.every(k => Object.hasOwn(value, k)));
}
function clock(t) {
  need(Number.isSafeInteger(t) && t > 0);
  return t;
}
function digest(x) {
  need(typeof x === "string" && x.length === 64 && /^[0-9a-f]+$/.test(x) && x !== "0".repeat(64));
  return x;
}
function block(b) {
  fields(b, ["number", "hash"]);
  need(typeof b.number === "string" && b.number.length <= 16 &&
       /^0x(?:0|[1-9a-f][0-9a-f]*)$/.test(b.number) && Number.isSafeInteger(Number(b.number)));
  need(typeof b.hash === "string" && b.hash.length === 66 && /^0x[0-9a-f]+$/.test(b.hash));
  digest(b.hash.slice(2));
  return [b.number, b.hash];
}
function bind(job) {
  fields(job, ["order", "terms", ...ROLES, "startsAt", "freezeAt", "closeAt",
               "chainId", "token", "payer", "first", "last"]);
  const { order, terms, worker, verifier, startsAt, freezeAt, closeAt,
          chainId, token, payer, first, last } = job;
  const ids = [order, terms, worker, verifier].map(digest);
  need(new Set(ids).size === ids.length);
  need(clock(startsAt) < clock(freezeAt) && freezeAt < clock(closeAt));
  need(chainId === "0x2105" && token === USDC && typeof payer === "string" &&
       payer.length === 42 && /^0x[0-9a-f]+$/.test(payer) && payer !== "0x"+"0".repeat(40));
  const low = block(first), high = block(last);
  need(Number(low[0]) <= Number(high[0]) && ((low[0] === high[0]) === (low[1] === high[1])));
  return sha(["agent-guild/pair/2/job", ...ids, startsAt, freezeAt, closeAt,
              chainId, token, payer, ...low, ...high]);
}

function observe(job, view) {
  const { chainId, token, payer, first, last } = view;
  need(chainId === job.chainId && token === job.token && payer === job.payer);
  for (const [seen, expected] of [[first, job.first], [last, job.last]]) {
    need(seen.number === expected.number && seen.hash === expected.hash);
  }
  const r = compare(view, view);
  need(r.status === "same supplied rows");
  // A five-column CSV cannot reveal a disagreement on transaction position.
  // Include the normalized evidence separately, without changing that CSV.
  const positions = view.receipts.map(t => [t.transactionHash, t.transactionIndex]);
  positions.sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0);
  const index = sha(["agent-guild/pair/2/positions", positions]);
  return sha(["agent-guild/pair/2/rows", r.count, r.bytes, r.sha256, r.scoped, index]);
}

function seal(key, role, salt, rows) {
  need(ROLES.includes(role));
  return sha(["agent-guild/pair/2/commit", key, role, digest(salt), digest(rows)]);
}

// Only the digest may enter the first round. The private record is exported
// deliberately, so serializing the return value does not also send the answer.
export function prepare(job, role, view) {
  const key = bind(job);
  const rows = observe(job, view);
  const salt = randomBytes(32).toString("hex");
  const commitment = seal(key, role, salt, rows);
  return Object.freeze({ commitment, privateRecord: () => ({ role, salt, rows }) });
}

// A record is an authenticated reader's local normalization of a log entry.
// The exclusive cutoffs use the recorder's UTC seconds, never a sender claim.
function commits(job, log) {
  const key = bind(job);
  need(Array.isArray(log) && log.length === 2);
  const map = new Map();
  let prev = job.startsAt;
  for (const entry of log) {
    fields(entry, ["role", "at", "commitment"]);
    const { role, at, commitment } = entry;
    need(ROLES.includes(role) && !map.has(role) && clock(at) >= prev && at < job.freezeAt);
    prev = at;
    map.set(role, digest(commitment));
  }
  need(map.get("worker") !== map.get("verifier"));
  const pair = sha(["agent-guild/pair/2/both", key, map.get("worker"), map.get("verifier")]);
  return { key, map, pair };
}

// Use only the same two independently retained commitments on both sides.
export function open(job, log, record, now) {
  const { key, map, pair } = commits(job, log);
  fields(record, ["role", "salt", "rows"]);
  const { role, salt, rows } = record;
  need(clock(now) >= job.freezeAt && now < job.closeAt);
  need(seal(key, role, salt, rows) === map.get(role));
  return { role, pair, salt, rows };
}

export function comparePair(job, log, views) {
  try {
    need(Array.isArray(log) && log.length === 4);
    const { key, map, pair } = commits(job, log.slice(0, 2));
    const seen = new Map(), salts = new Set();
    let prev = job.freezeAt;
    for (const entry of log.slice(2)) {
      fields(entry, ["role", "pair", "salt", "rows", "at"]);
      const { role, salt, rows, at } = entry;
      need(clock(at) >= prev && at < job.closeAt && entry.pair === pair);
      prev = at;
      need(!seen.has(role) && !salts.has(salt) && map.get(role) === seal(key, role, salt, rows));
      seen.set(role, rows);
      salts.add(salt);
    }
    if (seen.get("worker") !== seen.get("verifier")) return hold("different row digests");
    if (views === undefined) return { status: "same claimed digest", authorized_actions: [] };
    fields(views, ROLES);
    for (const role of ROLES) {
      if (observe(job, views[role]) !== seen.get(role)) return hold("observation differs");
    }
    need(compare(views.worker, views.verifier).status === "same supplied rows");
    return { status: "same supplied rows", authorized_actions: [] };
  } catch {
    return hold("check assignment, log and observations");
  }
}
