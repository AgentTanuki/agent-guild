// Run with node example.mjs. The downstream counter and approval store are local stubs.
import assert from "node:assert/strict";
import { createApprovedGetHook } from "../../sdk/agentguild_approved_get.mjs";
import { at, makeRequest, approval, context, exampleQuote } from "./fixture.mjs";

const rows = [];
const jobs = [
  ["original", makeRequest(), exampleQuote()],
  ["different merchant", { ...makeRequest(), merchantId: "provider-b" }, exampleQuote()],
  ["different order", makeRequest("job-b"), exampleQuote()],
  ["different service", makeRequest(), exampleQuote(makeRequest("job-a", "translation").url)],
];
for (const [caseName, request, offer] of jobs) {
  let lookups = 0, reviews = 0;
  const hook = createApprovedGetHook({
    request,
    readApproval: async () => { lookups++; return approval(); },
    policy: async () => { reviews++; }, // Test double only. Never use a no-op policy in service.
    now: () => at,
  });
  const result = await hook(context(offer));
  const repeated = await hook(context(offer));
  assert.equal(repeated.abort, true);
  rows.push({ caseName, amount: offer.accepts[0].amount,
    lookups, reviews, result: result === undefined ? "passed_local_checks" : "hold" });
}
assert.deepEqual(rows.map(r => r.reviews), [1, 0, 0, 0]);
assert.deepEqual(rows.map(r => r.result), ["passed_local_checks", "hold", "hold", "hold"]);
console.log(JSON.stringify({ fictional: true, payments: 0, rows }, null, 2));
