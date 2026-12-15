import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { chmodSync, existsSync, linkSync, mkdtempSync, readFileSync,
  rmSync, symlinkSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { DatabaseSync } from "node:sqlite";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import { setTimeout as delay } from "node:timers/promises";
import {
  createGetGuard, createWorkerBudget, workerBudgetSummary, inspectWorkerClaim,
} from "../../../sdk/integrations/x402_get_guard.mjs";

const invoke = promisify(execFile);
const script = fileURLToPath(import.meta.url);
const target = "https://example.org/check?capability=fact-check&signed=false&ttl_seconds=3600";
const payee = "0x" + "10".repeat(20);
const token = "0x833589FCD6eDB6E08f4c7c32D4f71b54bda02913";
const offer = { amount: "10000", network: "eip155:8453", asset: token, payTo: payee,
  scheme: "exact", maxTimeoutSeconds: 300, extra: { name: "USD Coin", version: "2" } };
const order = { intent: "test-order-001-a", url: target, payTo: payee, amountAtomic: "10000",
  maxTimeoutSeconds: 300, expiresAtMs: Date.now() + 120_000 };
const observed = { method: "GET", status: 402, redirected: false, url: target };

function fixture() {
  const row = structuredClone(offer);
  const queryParams = Object.fromEntries(new URL(target).searchParams);
  const input = { type: "http", method: "GET", queryParams };
  return {
    paymentRequired: { x402Version: 2, resource: { url: target }, accepts: [row],
      extensions: { bazaar: { info: { input } } } },
    selectedRequirements: row,
  };
}

function gate(run, patch = {}) {
  return createGetGuard(run, { ...order, ...patch }, observed);
}

async function controls(dir) {
  const path = name => join(dir, name);
  const run = createWorkerBudget(path("control"), "40000");
  assert.throws(() => createWorkerBudget(path("control"), "40000"));
  let rejectedInputs = 0;
  for (const cap of ["0", "-1", "01", "+1", "1.0", "1e6", "1000000000000001", 10000, true, null]) {
    assert.throws(() => createWorkerBudget(path("invalid"), cap));
    assert(!existsSync(path("invalid")));
    assert.throws(() => gate(run, { amountAtomic: cap }));
    rejectedInputs += 2;
  }
  for (const p of [{ intent: "short" }, { maxTimeoutSeconds: true }, { maxTimeoutSeconds: 300.1 },
    { maxTimeoutSeconds: 3601 }, { payTo: "0x" + "00".repeat(20) }, { payTo: payee.slice(0, -1) },
    { expiresAtMs: 1.2 }, { intent: 12 }, { buyer: {} }, { allow: true }]) {
    assert.throws(() => gate(run, p));
    rejectedInputs++;
  }
  for (const url of ["http://example.org/", "https://name@example.org/", "https://example.org/#",
    "https://example.org//b", "https://example.org/../b", "https://example.org/%2e",
    target + "&signed=true", target + "&SIGNED=true", target + "&key=aa%20bb", target + "&key=aa+bb",
    target + "&name=", target + "&__proto__=a", target + "&a=1;v=2", target + "&constructor=x",
    target + "\r\n", "https://example.org/?", "https://example.org/?q=" + "a".repeat(257)]) {
    assert.throws(() => createGetGuard(run, { ...order, url }, { ...observed, url }));
    rejectedInputs++;
  }
  for (const patch of [{ method: "POST" }, { redirected: true }, { status: 200 }, { status: "402" },
    { url: target.replace("false", "true") }, { body: "" }]) {
    assert.throws(() => createGetGuard(run, order, { ...observed, ...patch }));
    rejectedInputs++;
  }
  const hook = gate(run);
  const expired = gate(run, { expiresAtMs: 1 });
  assert.equal((await expired(fixture())).reason, "agent_guild_expired");
  const noAuthority = { paymentProven: false, authorizesPayment: false, authorizesRetry: false };
  assert.deepEqual(inspectWorkerClaim(run, order), { status: "no_local_claim", ...noAuthority });
  let changed = 0;
  async function veto(doc) {
    const answer = await hook(doc);
    assert.equal(answer.abort, true);
    assert.match(answer.reason, /^agent_guild_(terms_mismatch|hold)$/);
    assert(!JSON.stringify(answer).includes("private"));
    assert.equal(workerBudgetSummary(run).claims, 0);
    changed++;
  }
  for (const patch of [{ asset: "0x" + "12".repeat(20) }, { payTo: token }, { payTo: undefined },
    { network: "eip155:1" }, { amount: "1000000" }, { amount: "5000" }, { amount: "010000" },
    { amount: "10000.0" }, { amount: 10000 }, { scheme: "upto" }, { maxTimeoutSeconds: 301 },
    { maxTimeoutSeconds: "300" }, { extra: { ...offer.extra, assetTransferMethod: "permit2" } },
    { extra: {} }, { extra: { name: "Other", version: "2" } }, { note: "ignored?" }]) {
    const doc = fixture();
    Object.assign(doc.selectedRequirements, patch);
    await veto(doc);
  }
  for (const change of [
    (d, h) => { h.accepts = []; }, (d, h) => { h.accepts.push(h.accepts[0]); },
    (d, h) => { h.accepts = [{ ...offer, amount: "99999" }]; },
    (d, h) => { h.x402Version = 1; }, (d, h) => { h.x402Version = "2"; },
    (d, h) => { h.resource.url = target.replace("false", "true"); },
    (d, h) => { h.resource.url = target.split("?")[0]; },
    (d, h) => { h.resource.url = target.replace("example.org", "elsewhere.invalid"); },
    (d, h) => { delete h.extensions; }, (d, h) => { delete h.resource; },
    (d, h, i) => { i.type = "mcp"; }, (d, h, i) => { i.method = "POST"; },
    (d, h, i) => { i.queryParams.signed = "true"; }, (d, h, i) => { i.queryParams.signed = false; },
    (d, h, i) => { delete i.queryParams.signed; }, (d, h, i) => { i.body = {}; },
    (d, h) => { d.selectedRequirements = null; },
  ]) {
    const doc = fixture();
    const h = doc.paymentRequired;
    change(doc, h, h.extensions.bazaar.info.input);
    await veto(doc);
  }
  await veto(undefined);
  await veto({ get paymentRequired() { throw new Error("private data"); } });
  // Mutating a caller-owned plan after the factory returns cannot expand it.
  const changedOrder = { ...order };
  const once = createGetGuard(run, changedOrder, observed);
  changedOrder.amountAtomic = "5";
  assert.equal(await once(fixture()), undefined);
  assert.equal((await once(fixture())).reason, "agent_guild_already_claimed");
  assert.deepEqual(inspectWorkerClaim(run, order), { status: "same_claim", ...noAuthority });
  for (const patch of [{ payTo: token }, { amountAtomic: "20000" }, { expiresAtMs: 1 },
    { url: target.replace("false", "true") }, { maxTimeoutSeconds: 301 }]) {
    assert.deepEqual(inspectWorkerClaim(run, { ...order, ...patch }), { status: "different_terms", ...noAuthority });
  }
  const altered = fixture();
  altered.selectedRequirements.amount = "20000";
  assert.equal((await gate(run, { amountAtomic: "20000" })(altered)).reason, "agent_guild_already_claimed");
  const remaining = workerBudgetSummary(run);
  assert.equal(remaining.remainingAtomic, "30000");
  const file = readFileSync(run.file);
  for (const value of [payee, target, order.intent]) assert(!file.includes(value));
  assert.equal((await gate({ ...run, id: "11".repeat(32) })(fixture())).reason, "agent_guild_hold");
  assert.equal((await gate({ ...run, capAtomic: "50000" })(fixture())).reason, "agent_guild_hold");
  const other = createWorkerBudget(path("other"), "40000");
  assert.equal((await gate({ ...run, file: other.file })(fixture())).reason, "agent_guild_hold");
  assert.throws(() => createWorkerBudget(":memory:", "5000"));
  const largest = createWorkerBudget(path("max"), "1000000000000000");
  const expensive = fixture();
  expensive.selectedRequirements.amount = largest.capAtomic;
  assert.equal(await gate(largest, { amountAtomic: largest.capAtomic })(expensive), undefined);
  assert.equal(workerBudgetSummary(largest).remainingAtomic, "0");
  const otherIntent = { intent: "test-order-002-b" };
  assert.equal((await gate(largest, otherIntent)(fixture())).reason, "agent_guild_budget_exhausted");
  const missing = path("missing");
  assert.equal((await gate({ ...run, file: missing })(fixture())).reason, "agent_guild_hold");
  assert(!existsSync(missing));
  symlinkSync(run.file, path("link"));
  assert.equal((await gate({ ...run, file: path("link") })(fixture())).reason, "agent_guild_hold");
  chmodSync(other.file, 0o644);
  assert.equal((await gate(other)(fixture())).reason, "agent_guild_hold");
  chmodSync(other.file, 0o600);
  linkSync(other.file, path("other-copy"));
  assert.equal((await gate(other)(fixture())).reason, "agent_guild_hold");
  const broken = createWorkerBudget(path("broken"), "40000");
  writeFileSync(broken.file, "invalid");
  assert.equal((await gate(broken)(fixture())).reason, "agent_guild_hold");
  const db = new DatabaseSync(run.file);
  db.exec("UPDATE budget SET held = 0");
  db.close();
  assert.equal((await gate(run, otherIntent)(fixture())).reason, "agent_guild_hold");
  assert.throws(() => workerBudgetSummary(run));
  return { rejectedInputs, changed };
}

async function child() {
  const run = JSON.parse(process.argv[3]);
  const idx = Number(process.argv[4]);
  if (idx < 8) {
    writeFileSync(run.file + ".ready" + idx, "", { flag: "wx" });
    const stop = Date.now() + 12000;
    while (!existsSync(run.file + ".begin")) {
      if (Date.now() >= stop) throw new Error("barrier timeout");
      await delay(5);
    }
  }
  const answer = [];
  for (let i = 0; i < 10; i++) {
    const key = (i + idx) % 10;
    const got = await gate(run, { intent: "simulated-batch-order-" + key })(fixture());
    answer.push([key, got?.reason ?? "claimed"]);
  }
  console.log(JSON.stringify(answer));
}

async function parallel(dir) {
  const run = createWorkerBudget(join(dir, "overlap"), "50000");
  async function launch(i) {
    const out = await invoke(process.execPath, [script, "worker", JSON.stringify(run), String(i)],
      { timeout: 20000 });
    return JSON.parse(out.stdout);
  }
  const all = Array.from({ length: 8 }, (_, i) => launch(i));
  // Let the processes reach the gate together. No one gets a head start
  // while the next process is still starting its JS runtime.
  const stop = Date.now() + 10000;
  while (all.some((_, i) => !existsSync(run.file + ".ready" + i))) {
    if (Date.now() >= stop) throw new Error("worker startup timeout");
    await delay(5);
  }
  writeFileSync(run.file + ".begin", "", { flag: "wx" });
  const groups = await Promise.all(all);
  const results = groups.flat();
  const claimed = results.filter(r => r[1] === "claimed");
  assert.equal(claimed.length, 5);
  assert.equal(new Set(claimed.map(r => r[0])).size, 5);
  assert.equal(results.filter(r => r[1] === "agent_guild_already_claimed").length, 35);
  assert.equal(results.filter(r => r[1] === "agent_guild_budget_exhausted").length, 40);
  const totals = workerBudgetSummary(run);
  assert.deepEqual(totals, { claims: 5, capAtomic: "50000", heldAtomic: "50000", remainingAtomic: "0" });
  const restarted = await launch(9);
  assert.equal(restarted.filter(r => r[1] === "claimed").length, 0);
  assert.deepEqual(workerBudgetSummary(run), totals);
  const lost = createWorkerBudget(join(dir, "lost"), "20000");
  await assert.rejects(invoke(process.execPath, [script, "interrupted", JSON.stringify(lost)],
    { timeout: 15000 }), err => err.code === 17);
  assert.equal((await gate(lost)(fixture())).reason, "agent_guild_already_claimed");
  assert.equal(workerBudgetSummary(lost).remainingAtomic, "10000");
  return { workers: groups.length, attempts: results.length, admitted: claimed.length,
    restartAdmitted: 0, interruptedHeld: 1 };
}

if (process.argv[2] === "worker") {
  await child();
} else if (process.argv[2] === "interrupted") {
  assert.equal(await gate(JSON.parse(process.argv[3]))(fixture()), undefined);
  process.exit(17); // no downstream result or cleanup after a committed claim
} else {
  const dir = mkdtempSync(join(tmpdir(), "ag-budget-controls-"));
  try {
    console.log(JSON.stringify({ ...(await controls(dir)), ...(await parallel(dir)) }));
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}
