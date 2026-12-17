// Offline integration. The registered scheme is a counter, with no signer.
import test from "node:test";
import assert from "node:assert/strict";
import { x402Client } from "@x402/core/client";
import { createApprovedGetHook } from "../../sdk/agentguild_approved_get.mjs";
import { at, approval, makeRequest, exampleQuote } from "./fixture.mjs";

function isolated(request, readApproval, policy) {
  const counts = { policy: 0, scheme: 0 };
  const client = new x402Client();
  client.register("eip155:8453", {
    scheme: "exact",
    async createPaymentPayload() {
      counts.scheme++;
      throw Error("end of dry run");
    },
  });
  client.onBeforePaymentCreation(createApprovedGetHook({
    request, readApproval, now: () => at,
    policy: async ctx => { counts.policy++; return policy(ctx); },
  }));
  return { counts, client };
}

test("x402 stops before a separate policy review on a different order", async () => {
  const { client, counts } = isolated(makeRequest("job-b"), approval, () => {});
  await assert.rejects(client.createPaymentPayload(exampleQuote()), /aborted/);
  assert.deepEqual(counts, { policy: 0, scheme: 0 });
});

test("x402 stops when policy refuses or approval changes", async () => {
  for (const reject of [true, false]) {
    const current = approval();
    const { client, counts } = isolated(makeRequest(), () => current, () => {
      if (reject) return { abort: true, reason: "test refusal" };
      current.state = "withdrawn";
    });
    await assert.rejects(client.createPaymentPayload(exampleQuote()), /aborted/);
    assert.deepEqual(counts, { policy: 1, scheme: 0 });
  }
});

test("the first approved match reaches the empty test scheme, retries stop earlier", async () => {
  const { client, counts } = isolated(makeRequest(), approval, () => {});
  const tries = await Promise.allSettled(Array.from({ length: 8 },
    () => client.createPaymentPayload(exampleQuote())));
  assert.equal(tries.filter(x => x.reason?.message === "end of dry run").length, 1);
  assert.equal(tries.filter(x => x.reason?.message.includes("aborted")).length, 7);
  assert.deepEqual(counts, { policy: 1, scheme: 1 });
});
