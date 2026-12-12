import assert from "node:assert/strict";

import { createPaymentPolicy } from "../../../sdk/integrations/payanagent_payment_policy.mjs";
import { createPaymentPolicy as fromSource } from "../../../sdk/integrations/payanagent_payment_policy.entry.mjs";

const calls = [];
const signer = {
  address: "0x" + "88".repeat(20),
  async signMessage() {
    calls.push("proof");
    return "0x" + "11".repeat(65);
  },
};

function context(overrides = {}) {
  return {
    signer,
    walletAddress: signer.address,
    fetchImpl: async (url, init) => {
      if (url.endsWith("/.well-known/agent-guild-did.json")) {
        calls.push("issuer");
        return Response.json({ did: "did:key:zTestIssuer" });
      }
      calls.push("preview");
      assert.equal(new URL(url).pathname, "/wallet-binding/protected-decision/preview");
      assert.equal(init.method, "POST");
      assert.equal(init.credentials, "omit");
      assert.equal(init.redirect, "error");
      assert.ok(!init.headers["X-Guild-Caller-Proof"]);
      const body = JSON.parse(init.body);
      assert.deepEqual(body, { payment, capability: null, max_fee_credits: 10 });
      return Response.json({ ...preview, eligible: true, pricing, gaps: [],
        purchase: { method: "POST", path: "/wallet-binding/protected-decision" } });
    },
    createUnguardedPaidFetch: () => async (url, init) => {
      const path = new URL(url).pathname;
      calls.push(path);
      assert.equal(Boolean(init.headers["X-Guild-Caller-Proof"]),
        path === "/wallet-binding/protected-decision");
      return new Response("{}", { status: 402 });
    },
    payanAgentBaseUrl: "https://payanagent.example",
    ...overrides,
  };
}

const selectedRequirements = {
  scheme: "exact", network: "eip155:8453",
  asset: "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913",
  amount: "25000", payTo: "0x" + "66".repeat(20),
};
const resource = "https://payanagent.example/x402/test";
const request = { paymentRequired: { resource: { url: resource } }, selectedRequirements };
const { payTo, ...fields } = selectedRequirements;
const payment = { ...fields, pay_to: payTo, resource };
const preview = {
  contract: "agent-guild/protected-value-preview/v1",
  cost_credits: 0, required_value_tier: "micro",
  payment, capability: null, max_fee_credits: 10,
};
const pricing = {
  contract: "agent-guild/protected-value-pricing/v1",
  network: payment.network, asset: payment.asset, immutable: true,
  credit_usd: 0.001, basis_points: 25,
  minimum_fee_credits: 10, maximum_fee_credits: 10_000_000,
  protected_amount_atomic: payment.amount, protected_value_tier: "micro",
  fee_credits: 10, fee_atomic_usdc: "10000", fee_usd: 0.01,
  clamped_to_minimum: true, clamped_to_maximum: false,
};

for (const create of [fromSource, createPaymentPolicy]) {
  const options = { maxDecisionFeeCredits: 10, host: "https://guild.example" };
  const unbound = create(context({
    fetchImpl: async () => {
      calls.push("preview");
      return Response.json({ ...preview, eligible: false, pricing: null,
        purchase: null, gaps: ["exact_wallet_not_bound_to_registered_agent"] });
    },
  }), options);
  const noCoverage = await unbound(request);
  assert.equal(noCoverage.abort, true);
  assert.match(noCoverage.reason, /exact_wallet_not_bound_to_registered_agent/);
  assert.deepEqual(calls.splice(0), ["preview"]);

  const unpaid = await create(context(), options)(request);
  assert.equal(unpaid.abort, true);
  assert.match(unpaid.reason, /requires payment/);
  assert.deepEqual(calls.splice(0),
    ["preview", "issuer", "proof", "/wallet-binding/protected-decision"]);

  const capped = await create(context(), { ...options, maxAmountAtomic: "24999" })(request);
  assert.equal(capped.abort, true);
  assert.match(capped.reason, /maxAmountAtomic/);
  assert.deepEqual(calls, []);

  const standard = await create(context(), { ...options, mode: "standard" })(request);
  assert.equal(standard.abort, true);
  assert.match(standard.reason, /requires payment/);
  assert.deepEqual(calls.splice(0), ["/wallet-binding/decision"]);
}

assert.throws(() => createPaymentPolicy(context(), { mode: "anything" }),
  /must be protected or standard/);
assert.throws(() => createPaymentPolicy(context(), { maxRisk: 101 }),
  /between 0 and 100/);
assert.throws(() => createPaymentPolicy({ ...context(), signer: null }),
  /must expose an EVM signer/);
assert.throws(() => createPaymentPolicy({
  ...context(), createUnguardedPaidFetch: null,
}), /must expose createUnguardedPaidFetch/);

console.log("payanagent payment policy: protected default, unpaid, cap, standard, validation ok");
