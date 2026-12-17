import test from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { chmodSync, mkdtempSync, realpathSync, rmSync, existsSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { createApprovedGetHook } from "../../sdk/agentguild_approved_get.mjs";
import { createReviewJournal, reviewReservation } from "../../sdk/agentguild_review_once.mjs";
import { at, makeRequest, approval, context } from "./fixture.mjs";

function setup(t) {
  const dir = mkdtempSync(join(realpathSync(tmpdir()), "guild-order-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const path = join(dir, "journal.sqlite3");
  const identity = createReviewJournal(path);
  return { dir, path, identity, orderId: "shared-1" };
}

async function run(count, data) {
  const workers = [];
  const script = fileURLToPath(new URL("./worker.mjs", import.meta.url));
  try {
    for (let i = 0; i < count; i++) {
      const p = spawn(process.execPath, [script], {
        env: { PATH: process.env.PATH }, stdio: ["pipe", "pipe", "inherit"], timeout: 12000,
      });
      const w = { p, ready: once(p.stdout, "data"), done: once(p, "close"), text: "" };
      p.stdout.on("data", bytes => { w.text += bytes.toString(); });
      workers.push(w);
    }
    await Promise.all(workers.map(w => w.ready));
    assert.ok(workers.every(w => w.text === "ready\n"));
    for (const w of workers) w.p.stdin.end(JSON.stringify(data) + "\n");
    return await Promise.all(workers.map(async w => {
      const [code] = await w.done;
      if (data.crash) {
        assert.equal(code, 77);
        return null;
      }
      assert.equal(code, 0);
      return JSON.parse(w.text.split("\n")[1]);
    }));
  } finally {
    for (const { p } of workers) if (p.exitCode === null && p.signalCode === null) p.kill();
  }
}

test("eight independent processes and a new client after restart", async t => {
  const data = setup(t);
  const rows = await run(8, data);
  assert.equal(rows.filter(r => r.reviews === 1 && !r.held).length, 1);
  assert.equal(rows.filter(r => r.reviews === 0 && r.held).length, 7);
  assert.deepEqual(await run(1, data), [{ reviews: 0, held: true }]);
  assert.deepEqual(await run(1, { ...data, orderId: "shared-2" }), [{ reviews: 1, held: false }]);
});

test("worker dies at review entry, replacement cannot review again", async t => {
  const data = setup(t);
  await run(1, { ...data, crash: true });
  assert.deepEqual(await run(1, data), [{ reviews: 0, held: true }]);
});

test("policy rejection consumes its slot", async t => {
  const data = setup(t);
  assert.deepEqual(await run(1, { ...data, reject: true }), [{ reviews: 1, held: true }]);
  assert.deepEqual(await run(1, data), [{ reviews: 0, held: true }]);
});

test("missing, nonprivate and substituted journals fail closed", t => {
  const data = setup(t);
  const { path, dir, identity } = data;
  const missing = join(dir, "missing.db");
  assert.throws(() => createReviewJournal(path));
  assert.throws(() => reviewReservation(missing, identity)("r1"));
  assert.equal(existsSync(missing), false);
  const wrong = join(dir, "other.db");
  createReviewJournal(wrong);
  assert.throws(() => reviewReservation(wrong, identity)("r1"));
  chmodSync(path, 0o644);
  assert.throws(() => reviewReservation(path, identity)("r1"));
  chmodSync(path, 0o600);
  const reserve = reviewReservation(path, identity);
  assert.equal(reserve(""), false);
  assert.equal(reserve("r1"), true);
  assert.equal(reserve("r1"), false);
});

test("hold if a reservation is ambiguous, refused, unavailable or takes too long", async () => {
  for (const outcome of ["slow", "exception", "revoked", 1, null, undefined, false]) {
    let count = 0;
    let clock = at;
    const record = approval();
    const hook = createApprovedGetHook({
      request: makeRequest(), readApproval: () => record, now: () => clock,
      reserveReview: async () => {
        if (outcome === "slow") { clock = record.expiresAtMs; return true; }
        if (outcome === "revoked") { record.state = "revoked"; return true; }
        if (outcome === "exception") throw Error("journal unavailable");
        return outcome;
      },
      policy: () => { count++; },
    });
    assert.equal((await hook(context())).abort, true);
    assert.equal(count, 0);
  }
});

test("a wrong quote leaves the reservation available to the correct order", async t => {
  const { path, identity } = setup(t);
  let count = 0;
  const options = {
    request: makeRequest(), readApproval: approval, now: () => at,
    reserveReview: reviewReservation(path, identity), policy: () => { count++; },
  };
  const denied = context();
  denied.selectedRequirements.amount = "10001";
  assert.equal((await createApprovedGetHook(options)(denied)).abort, true);
  assert.equal(await createApprovedGetHook(options)(context()), undefined);
  assert.equal((await createApprovedGetHook(options)(context())).abort, true);
  assert.equal(count, 1);
});
