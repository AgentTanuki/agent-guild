// Two invented requests, one frozen order. No wallet, keys, fees or network.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {x402Client, x402HTTPClient} from "@x402/core/client";
import {createAgentGuildX402PaymentPolicy} from "../../sdk/integrations/x402_payment_policy.mjs";

globalThis.fetch = async () => { throw new Error("offline only"); };
const pair = JSON.parse(readFileSync(new URL("./pair.json", import.meta.url), "utf8"));
const {resource, ...offer} = pair.expectedPayment;
const rows = [];
assert.equal(pair.offers.length, 2);
assert.deepEqual(pair.offers.map(x => x.expectedDecisionCalls), [1, 0]);
assert.equal(pair.offers[0].url, resource);
assert.equal(pair.offers[1].url, resource.replace("=blue", "=green"));

for (const {url, sample, expectedDecisionCalls} of pair.offers) {
  const client = new x402Client();
  const http = new x402HTTPClient(client);
  const count = {decision: 0, issuer: 0, builder: 0};
  // Both the quote and its declared URL are syntactically valid.
  const ask = {x402Version: 2, resource: {url}, accepts: [{...offer, extra: {name: "USD Coin", version: "2"}}]};
  const header = Buffer.from(JSON.stringify(ask)).toString("base64");
  const read = http.getPaymentRequiredResponse(name =>
    name.toUpperCase() === "PAYMENT-REQUIRED" ? header : null, ask);
  assert.deepEqual(read, ask);
  client.register("eip155:8453", {
    scheme: "exact",
    async createPaymentPayload() {
      count.builder++;
      throw new Error("inert builder");
    },
  });
  client.onBeforePaymentCreation(createAgentGuildX402PaymentPolicy({
    expectedPayment: pair.expectedPayment,
    meteredFetch: async () => { count.decision++; throw new Error("inert decision"); },
    fetchImpl: async () => { count.issuer++; throw new Error("inert issuer"); },
  }));
  await assert.rejects(client.createPaymentPayload(read),
    expectedDecisionCalls ? /inert decision/ : /expectedPayment/);
  assert.deepEqual(count, {decision: expectedDecisionCalls, issuer: 0, builder: 0});
  rows.push({sample, ...count});
}
console.log(JSON.stringify(rows));
