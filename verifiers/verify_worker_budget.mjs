// Offline integration using the installed official client. No signer,
// network, secrets, or wallet code. Only inert payload counters are used.
import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { x402Client } from "@x402/core/client";
import {
  createWorkerBudget, createGetGuard, workerBudgetSummary,
} from "../sdk/integrations/x402_get_guard.mjs";

const wallet = "0x" + "31".repeat(20);
const usdc = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913";

function fixture(signed, amount) {
  const method = "GET";
  const url = "https://seller.example/check?capability=fact-check&signed=" + signed + "&ttl_seconds=3600";
  const input = { type: "http", method, queryParams: Object.fromEntries(new URL(url).searchParams) };
  return {
    x402Version: 2, resource: { url },
    extensions: { bazaar: { info: { input } } },
    accepts: [{ network: "eip155:8453", scheme: "exact", asset: usdc, payTo: wallet,
      amount, maxTimeoutSeconds: 300, extra: { name: "USD Coin", version: "2" } }],
  };
}

function label(i) { return "simulated-order-" + i; }

// The caller supplies only two sanitized public challenges for this test.
// All cases here are simulations. Never feed payment payloads to the verifier.
export async function verify({ basic, signed, payee, target }) {
  assert.equal(basic.resource.url, target);
  assert.notEqual(signed.resource.url, target);
  const counts = { next: 0, mockBuilder: 0, failedAfter: 0, failedBefore: 0 };
  const dir = mkdtempSync(join(tmpdir(), "ag-client-fixture-"));
  try {
    const budget = createWorkerBudget(join(dir, "ledger.db"), "50000");
    const get = { method: "GET", url: target, status: 402, redirected: false };
    function make(i, mode = "normal") {
      const client = new x402Client();
      client.register("eip155:8453", {
        scheme: "exact",
        async createPaymentPayload() {
          counts.mockBuilder++;
          if (mode === "builderThrows") throw new Error("simulation interrupted");
          return { x402Version: 2, payload: { simulation: true } };
        },
      });
      const order = { intent: label(i), url: target, payTo: payee, amountAtomic: "10000",
        maxTimeoutSeconds: 300, expiresAtMs: Date.now() + 60_000 };
      client.onBeforePaymentCreation(createGetGuard(budget, order, get));
      client.onBeforePaymentCreation(async () => {
        counts.next++;
        if (mode === "laterAbort") {
          counts.failedBefore++;
          return { abort: true, reason: "other policy refused" };
        }
      });
      client.onAfterPaymentCreation(async () => {
        if (mode === "afterThrows") {
          counts.failedAfter++;
          throw new Error("simulation missing result");
        }
      });
      return client;
    }
    const a = make(1);
    await assert.rejects(a.createPaymentPayload(signed), /agent_guild_terms_mismatch/);
    const dearer = structuredClone(basic);
    dearer.accepts[0].amount = "1000000";
    await assert.rejects(a.createPaymentPayload(dearer), /agent_guild_terms_mismatch/);
    const wrong = structuredClone(signed);
    wrong.accepts[0].amount = "10000";
    await assert.rejects(a.createPaymentPayload(wrong), /agent_guild_terms_mismatch/);
    assert.equal(counts.next, 0);
    assert.equal(counts.mockBuilder, 0);
    assert.equal(workerBudgetSummary(budget).claims, 0);
    // Reuse the same 402 object concurrently, across distinct client instances.
    const first = await Promise.allSettled(Array.from({ length: 12 },
      () => make(1).createPaymentPayload(basic)));
    assert.equal(first.filter(r => r.status === "fulfilled" && r.value.payload.simulation).length, 1);
    assert.equal(first.filter(r => r.status === "rejected" && /already_claimed/.test(r.reason.message)).length, 11);
    const faults = [["laterAbort", /other policy refused/],
      ["builderThrows", /simulation interrupted/], ["afterThrows", /simulation missing result/]];
    for (const [i, [mode, reason]] of faults.entries()) {
      await assert.rejects(make(i + 2, mode).createPaymentPayload(basic), reason);
      await assert.rejects(make(i + 2).createPaymentPayload(basic), /already_claimed/);
    }
    await make(5).createPaymentPayload(basic);
    await assert.rejects(make(6).createPaymentPayload(basic), /budget_exhausted/);
    const summary = workerBudgetSummary(budget);
    assert.deepEqual(summary, { claims: 5, capAtomic: "50000", heldAtomic: "50000", remainingAtomic: "0" });
    assert.deepEqual(counts, { next: 5, mockBuilder: 4, failedAfter: 1, failedBefore: 1 });
    return { rejectedBeforeOtherHooks: 3, sameOrderCalls: 12, admittedForSameOrder: 1,
      downstreamFailuresHeld: 3, summary, counters: counts, signatures: 0, payments: 0 };
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const basic = fixture("false", "10000");
  const signed = fixture("true", "1000000");
  const result = await verify({ basic, signed, payee: wallet, target: basic.resource.url });
  console.log(JSON.stringify(result));
}
