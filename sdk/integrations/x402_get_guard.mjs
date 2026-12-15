// Offline, single-host guard for one approved GET per worker client.
// Base mainnet USDC, x402 v2 exact, one simple offer with a Bazaar GET.
// Read docs/WORKER_BUDGET.md before use. This code cannot verify a signer,
// issue a payment, or establish settlement. There is no automatic release.

import { closeSync, lstatSync, openSync } from "node:fs";
import { dirname, isAbsolute, resolve } from "node:path";
import { createHash, randomBytes } from "node:crypto";
import { isDeepStrictEqual } from "node:util";
import { DatabaseSync } from "node:sqlite";

const USDC = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913";
const LIMIT = 1_000_000_000_000_000; // one billion USDC
const error = () => { throw new Error("invalid worker budget or order"); };

function record(obj, keys) {
  if (!obj || Object.getPrototypeOf(obj) !== Object.prototype
      || !isDeepStrictEqual(Reflect.ownKeys(obj).sort(), [...keys].sort())
      || keys.some(k => !Object.hasOwn(Object.getOwnPropertyDescriptor(obj, k), "value"))) {
    error();
  }
}

function text(value, pattern) {
  if (typeof value !== "string" || !pattern.test(value)) error();
  return value;
}

function amount(value) {
  const n = Number(text(value, /^[1-9][0-9]{0,15}$/));
  if (!Number.isSafeInteger(n) || n > LIMIT) error();
  return n;
}

function address(value) {
  const s = text(value, /^0x[0-9a-fA-F]{40}$/).toLowerCase();
  if (s === "0x" + "0".repeat(40)) error();
  return s;
}

function digest(value) {
  return createHash("sha256").update(value, "utf8").digest("hex");
}

function location(file, existing) {
  if (!isAbsolute(file) || resolve(file) !== file || file.includes("\0")) error();
  const dir = lstatSync(dirname(file));
  if (!dir.isDirectory() || dir.uid !== process.getuid() || (dir.mode & 0o077)) error();
  if (existing) {
    const stat = lstatSync(file);
    if (!stat.isFile() || stat.nlink !== 1 || stat.uid !== process.getuid()
        || (stat.mode & 0o077) || stat.size === 0) error();
  }
}

function transaction(file, fn) {
  const db = new DatabaseSync(file, { allowExtension: false });
  try {
    db.exec("PRAGMA trusted_schema=OFF; PRAGMA busy_timeout=4000; PRAGMA synchronous=FULL; BEGIN IMMEDIATE");
    const result = fn(db);
    db.exec("COMMIT");
    return result;
  } finally {
    // A failed transaction rolls back on close. An ambiguous commit can
    // strand capacity. Never use an exception as permission for a retry.
    db.close();
  }
}

/** Provision once in an existing, private local directory. Persist the returned
 * descriptor outside the file. Workers only open an existing pinned budget. */
export function createWorkerBudget(file, capAtomic) {
  location(file, false);
  const cap = amount(capAtomic);
  const id = randomBytes(32).toString("hex");
  closeSync(openSync(file, "wx", 0o600));
  transaction(file, db => {
    db.exec("CREATE TABLE budget (id TEXT PRIMARY KEY, cap INTEGER NOT NULL, held INTEGER NOT NULL, "
      + "CHECK(held >= 0 AND held <= cap)) STRICT;"
      + "CREATE TABLE claims (intent TEXT PRIMARY KEY, binding TEXT NOT NULL, "
      + "amount INTEGER NOT NULL CHECK(amount > 0)) STRICT");
    db.prepare("INSERT INTO budget VALUES (?, ?, 0)").run(id, cap);
  });
  return Object.freeze({ file, id, capAtomic });
}

function descriptor(budget) {
  record(budget, ["file", "id", "capAtomic"]);
  const { file, id, capAtomic } = budget;
  text(id, /^[0-9a-f]{64}$/);
  if (typeof file !== "string") error();
  return { file, id, cap: amount(capAtomic) };
}

function withBudget({ file, id, cap }, claim, inspect = false) {
  location(file, true);
  return transaction(file, db => {
    const rows = db.prepare("SELECT id, cap, held FROM budget").all();
    if (rows.length !== 1 || rows[0].id !== id || rows[0].cap !== cap) error();
    const { held } = rows[0];
    const { n, total } = db.prepare(
      "SELECT count(*) AS n, coalesce(sum(amount), 0) AS total FROM claims"
    ).get();
    if (!Number.isSafeInteger(held) || held < 0 || held !== total || held > cap) error();
    if (!claim) {
      return { capAtomic: String(cap), heldAtomic: String(held),
        remainingAtomic: String(cap - held), claims: n };
    }
    const earlier = db.prepare("SELECT binding, amount FROM claims WHERE intent=?").get(claim.intent);
    if (inspect) {
      const status = !earlier ? "no_local_claim"
        : earlier.binding === claim.binding && earlier.amount === claim.cost
          ? "same_claim" : "different_terms";
      return { status, paymentProven: false, authorizesPayment: false, authorizesRetry: false };
    }
    if (earlier) return "already_claimed";
    if (claim.cost > cap - held) return "budget_exhausted";
    if (Date.now() >= claim.deadline) return "expired";
    db.prepare("INSERT INTO claims VALUES (?, ?, ?)").run(claim.intent, claim.binding, claim.cost);
    const result = db.prepare("UPDATE budget SET held = held + ? WHERE id=? AND held=?")
      .run(claim.cost, id, held);
    if (result.changes !== 1) error();
    return null;
  });
}

export function workerBudgetSummary(budget) {
  return withBudget(descriptor(budget), null);
}

/** Compare a retained approval with the original claim after a crash.
 * Absence of a local claim says nothing about payments outside this file. */
export function inspectWorkerClaim(budget, order) {
  return withBudget(descriptor(budget), plan(order), true);
}

// A deliberately small request vocabulary. A broader transport must enforce
// its own canonicalization, body, cookies, headers, redirects and authority.
function parseTarget(url) {
  text(url, /^https:\/\/[!-~]{1,2040}$/);
  const u = new URL(url);
  if (u.href !== url || u.username || u.password || /[#\\%+;]/.test(url)
      || !/^\/[A-Za-z0-9._~/-]*$/.test(u.pathname) || u.pathname.includes("//")) error();
  const pairs = [];
  const seen = new Set();
  if (url.includes("?")) {
    for (const part of u.search.slice(1).split("&")) {
      if (!/^[A-Za-z][A-Za-z0-9_-]{0,63}=[A-Za-z0-9._~-]{1,256}$/.test(part)) error();
      const [key, value] = part.split("=");
      if (seen.has(key.toLowerCase()) || ["constructor", "prototype"].includes(key.toLowerCase())) error();
      seen.add(key.toLowerCase());
      pairs.push([key, value]);
    }
  }
  return Object.fromEntries(pairs);
}

function plan(order) {
  record(order, ["intent", "url", "payTo", "amountAtomic", "maxTimeoutSeconds", "expiresAtMs"]);
  const label = text(order.intent, /^[a-zA-Z0-9_-]{16,128}$/);
  const query = parseTarget(order.url);
  const payee = address(order.payTo);
  const cost = amount(order.amountAtomic);
  const timeout = order.maxTimeoutSeconds;
  const deadline = order.expiresAtMs;
  if (!Number.isSafeInteger(timeout) || timeout < 1 || timeout > 3600
      || !Number.isSafeInteger(deadline) || deadline <= 0) error();
  const binding = digest(JSON.stringify(["GET", order.url, USDC, payee, cost, timeout, deadline]));
  return { intent: digest(label), binding, cost, deadline, timeout, payee, url: order.url, query };
}

function matches(p, context) {
  const required = context.paymentRequired;
  const offer = context.selectedRequirements;
  const input = required?.extensions?.bazaar?.info?.input;
  if (required?.x402Version !== 2 || required.resource?.url !== p.url
      || !Array.isArray(required.accepts) || required.accepts.length !== 1
      || !isDeepStrictEqual(offer, required.accepts[0])) return false;
  record(input, ["type", "method", "queryParams"]);
  record(offer, ["scheme", "network", "asset", "amount", "payTo", "maxTimeoutSeconds", "extra"]);
  return input.type === "http" && input.method === "GET"
    && isDeepStrictEqual(input.queryParams, p.query)
    && offer.scheme === "exact" && offer.network === "eip155:8453"
    && address(offer.asset) === USDC && address(offer.payTo) === p.payee
    && amount(offer.amount) === p.cost && offer.maxTimeoutSeconds === p.timeout
    && isDeepStrictEqual(offer.extra, { name: "USD Coin", version: "2" });
}

function abort(reason) {
  return { abort: true, reason: "agent_guild_" + reason };
}

/** Register FIRST, before any metered policy. Use one client per order.
 * The caller must bind the actual unsigned GET, parsed challenge and future
 * destination. Core hooks see the offer, not the original transport.
 * Undefined means only that this one local check did not veto the request. */
export function createGetGuard(budget, order, observed) {
  const store = descriptor(budget);
  const p = plan(order);
  record(observed, ["method", "url", "status", "redirected"]);
  if (observed.method !== "GET" || observed.status !== 402
      || observed.redirected !== false || observed.url !== p.url) error();
  return async function beforePaymentCreation(context) {
    try {
      if (!matches(p, context)) return abort("terms_mismatch");
      if (Date.now() >= p.deadline) return abort("expired");
      const reason = withBudget(store, p);
      if (reason) return abort(reason);
      if (Date.now() >= p.deadline) return abort("expired");
      return undefined;
    } catch {
      return abort("hold");
    }
  };
}
