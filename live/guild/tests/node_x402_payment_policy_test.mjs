import assert from "node:assert/strict";
import { createHash } from "node:crypto";

import { canon } from "../../../sdk/agentguild_verify.mjs";
import { didKeySigner } from "../../../sdk/agentguild_envelope_client.mjs";
import { createAgentGuildX402PaymentPolicy } from "../../../sdk/integrations/x402_payment_policy.mjs";

const B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz";

function b58encode(bytes) {
  let n = BigInt("0x" + Buffer.from(bytes).toString("hex"));
  let out = "";
  while (n > 0n) {
    out = B58[Number(n % 58n)] + out;
    n /= 58n;
  }
  for (const byte of bytes) {
    if (byte === 0) out = "1" + out;
    else break;
  }
  return out || "1";
}

const guild = didKeySigner("55".repeat(32));
const payTo = "0x" + "66".repeat(20);
const asset = "0x" + "77".repeat(20);
const buyerAddress = "0x" + "88".repeat(20);
const asOf = new Date("2026-08-07T18:00:00Z");

async function secure(unsigned) {
  const proof = {
    "@context": unsigned["@context"],
    type: "DataIntegrityProof",
    cryptosuite: "eddsa-jcs-2022",
    created: unsigned.validFrom,
    verificationMethod: `${guild.did}#${guild.did.slice(8)}`,
    proofPurpose: "assertionMethod",
  };
  const hashData = Buffer.concat([
    createHash("sha256").update(Buffer.from(canon(proof), "utf8")).digest(),
    createHash("sha256").update(Buffer.from(canon(unsigned), "utf8")).digest(),
  ]);
  const signature = await guild.sign(hashData);
  return { ...unsigned, proof: { ...proof, proofValue: "z" + b58encode(signature) } };
}

function response(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

const context = {
  paymentRequired: {
    resource: { url: "https://seller.example/research/42" },
  },
  selectedRequirements: {
    scheme: "exact",
    network: "eip155:8453",
    asset,
    amount: "25000",
    payTo,
    maxTimeoutSeconds: 300,
    extra: {},
  },
};

async function decisionFor(body, mutate = null) {
  const subject = {
    id: "did:key:zProvider",
    contract: "AGPD-1/1.0",
    payment: body.payment,
    counterparty: {
      resolution_status: "bound_registered",
      agent: {
        id: "agent_provider",
        did: "did:key:zProvider",
        capabilities: ["fact-check"],
      },
    },
    policy: {
      effective: {
        max_risk: Math.min(body.policy.max_risk, 32.99),
        min_confidence: Math.max(body.policy.min_confidence, 0.5),
      },
    },
    decision: "allow",
    reason: "exact signed allow",
  };
  if (mutate) mutate(subject);
  return secure({
    "@context": ["https://www.w3.org/ns/credentials/v2"],
    id: "urn:agent-guild:payment-decision:test",
    type: ["VerifiableCredential", "AgentGuildPaymentDecision"],
    issuer: guild.did,
    validFrom: "2026-08-07T17:59:00.000Z",
    validUntil: "2026-08-07T18:04:00.000Z",
    credentialSubject: subject,
  });
}

async function spendAuthorizationFor(body, mutate = null) {
  const subject = {
    id: `did:pkh:eip155:8453:${buyerAddress}`,
    contract: "AGSM-1/1.0",
    mandate_id: body.mandate_id,
    authorization_id_sha256: createHash("sha256")
      .update(body.authorization_id, "utf8").digest("hex"),
    payment: body.payment,
    authorized: true,
    decision: "allow",
    failures: [],
    idempotent_replay: false,
  };
  if (mutate) mutate(subject);
  return secure({
    "@context": ["https://www.w3.org/ns/credentials/v2"],
    id: "urn:agent-guild:spend-authorization:test",
    type: ["VerifiableCredential", "AgentGuildSpendAuthorization"],
    issuer: guild.did,
    validFrom: "2026-08-07T17:59:00.000Z",
    validUntil: "2026-08-07T18:04:00.000Z",
    credentialSubject: subject,
  });
}

const freeFetch = async url => {
  assert.equal(new URL(url).pathname, "/.well-known/agent-guild-did.json");
  return response({ did: guild.did });
};
let paidCalls = 0;
const paidFetch = async (url, init) => {
  paidCalls += 1;
  assert.equal(new URL(url).pathname, "/wallet-binding/decision");
  const body = JSON.parse(init.body);
  return response(await decisionFor(body));
};

const hook = createAgentGuildX402PaymentPolicy({
  host: "https://guild.example",
  fetchImpl: freeFetch,
  meteredFetch: paidFetch,
  capability: "fact-check",
  maxRisk: 40,
  minConfidence: 0.7,
  now: () => asOf,
});
assert.equal(await hook(context), undefined);
assert.equal(paidCalls, 1);

// An unpaid health check must never purchase even the policy decision.
// A damaged marker still indicates discovery. The billable method inside
// a HEAD quote can quite correctly say GET.
let discoveryCalls = 0;
const unexpected = async () => { discoveryCalls++; throw Error("unexpected I/O"); };
const quoteGuard = createAgentGuildX402PaymentPolicy({
  meteredFetch: () => unexpected(), fetchImpl: unexpected,
});
for (const fields of [
  { extensions: { "agent-guild-discovery": {
    info: { discovery_only: true, executable: false },
  }, bazaar: { info: { input: { method: "GET" } } } } },
  { extensions: { "agent-guild-discovery": null } },
  { error: "discovery_only: Do not pay this non-executable quote." },
  { error: "  DISCOVERY_ONLY: stale" },
  { discovery_only: true },
  { executable: false },
  { extensions: { bazaar: { info: { input: { method: "HEAD" } } } } },
]) {
  const declined = await quoteGuard({
    ...context, paymentRequired: { ...context.paymentRequired, ...fields },
  });
  assert.equal(declined.abort, true);
  assert.match(declined.reason, /discovery quote/);
}
assert.equal(discoveryCalls, 0);

let mandateCalls = 0;
const mandateSigner = {
  address: buyerAddress,
  async signMessage() { return "0x" + "12".repeat(65); },
};
const mandateHook = createAgentGuildX402PaymentPolicy({
  host: "https://guild.example",
  fetchImpl: async (url, init) => {
    if (new URL(url).pathname === "/.well-known/agent-guild-did.json") {
      return response({ did: guild.did });
    }
    mandateCalls += 1;
    assert.equal(new URL(url).pathname, "/mandates/authorize");
    assert.ok(init.headers["X-Guild-Caller-Proof"]);
    assert.equal(init.headers["user-agent"],
      "agent-guild-x402-payment-policy/2.3.0");
    const body = JSON.parse(init.body);
    assert.equal(body.mandate_id, "agsm_12345678");
    assert.equal(body.authorization_id, "payment-attempt-1234");
    return response(await spendAuthorizationFor(body));
  },
  evmSigner: mandateSigner,
  mandateId: "agsm_12345678",
  mandateAuthorizationId: () => "payment-attempt-1234",
  now: () => asOf,
});
assert.equal(await mandateHook(context), undefined);
assert.equal(mandateCalls, 1);

const reused = await mandateHook(context);
assert.equal(reused.abort, true);
assert.match(reused.reason, /was reused/);

const generatedIds = [];
const generatedIdHook = createAgentGuildX402PaymentPolicy({
  host: "https://guild.example",
  fetchImpl: async (url, init) => {
    if (new URL(url).pathname === "/.well-known/agent-guild-did.json") {
      return response({ did: guild.did });
    }
    const body = JSON.parse(init.body);
    generatedIds.push(body.authorization_id);
    return response(await spendAuthorizationFor(body));
  },
  evmSigner: mandateSigner,
  mandateId: "agsm_12345678",
  now: () => asOf,
});
assert.equal(await generatedIdHook(context), undefined);
assert.equal(await generatedIdHook(context), undefined);
assert.equal(new Set(generatedIds).size, 2);

assert.throws(
  () => createAgentGuildX402PaymentPolicy({
    fetchImpl: freeFetch,
    evmSigner: mandateSigner,
    mandateAuthorizationId: () => "payment-attempt-1234",
  }),
  /without mandateId/
);

assert.throws(
  () => createAgentGuildX402PaymentPolicy({
    fetchImpl: freeFetch,
    meteredFetch: paidFetch,
    mandateId: "agsm_12345678",
    mandateAuthorizationId: "payment-attempt-1234",
  }),
  /per-invocation function/
);

let composedBudgetCalls = 0;
let composedTrustCalls = 0;
const composedHook = createAgentGuildX402PaymentPolicy({
  host: "https://guild.example",
  fetchImpl: async (url, init) => {
    if (new URL(url).pathname === "/.well-known/agent-guild-did.json") {
      return response({ did: guild.did });
    }
    composedBudgetCalls += 1;
    return response(await spendAuthorizationFor(JSON.parse(init.body)));
  },
  meteredFetch: async (_url, init) => {
    composedTrustCalls += 1;
    return response(await decisionFor(JSON.parse(init.body)));
  },
  evmSigner: mandateSigner,
  mandateId: "agsm_12345678",
  capability: "fact-check",
  maxRisk: 40,
  minConfidence: 0.7,
  now: () => asOf,
});
assert.equal(await composedHook(context), undefined);
assert.equal(composedBudgetCalls, 1);
assert.equal(composedTrustCalls, 1);

const tamperedHook = createAgentGuildX402PaymentPolicy({
  host: "https://guild.example",
  fetchImpl: freeFetch,
  meteredFetch: async (_url, init) => {
    const body = JSON.parse(init.body);
    return response(await decisionFor(
      body, subject => { subject.payment.amount = "25001"; }));
  },
  now: () => asOf,
});
const tampered = await tamperedHook(context);
assert.equal(tampered.abort, true);
assert.match(tampered.reason, /invalid, stale, inexact/);

const unpaid = await createAgentGuildX402PaymentPolicy({
  host: "https://guild.example",
  fetchImpl: freeFetch,
  meteredFetch: async () => response({ error: "payment required" }, 402),
  now: () => asOf,
})(context);
assert.equal(unpaid.abort, true);
assert.match(unpaid.reason, /requires payment/);

let shouldNotPay = 0;
const tooLarge = await createAgentGuildX402PaymentPolicy({
  fetchImpl: freeFetch,
  meteredFetch: async () => { shouldNotPay += 1; return response({}); },
  maxAmountAtomic: "24999",
})(context);
assert.equal(tooLarge.abort, true);
assert.match(tooLarge.reason, /maxAmountAtomic/);
assert.equal(shouldNotPay, 0);

const usdc = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913";
const protectedContext = {
  ...context,
  selectedRequirements: { ...context.selectedRequirements, asset: usdc, amount: "10000000000" },
};
const pricing = {
  contract: "agent-guild/protected-value-pricing/v1",
  network: "eip155:8453", asset: usdc, immutable: true,
  credit_usd: 0.001, basis_points: 25,
  minimum_fee_credits: 10, maximum_fee_credits: 10_000_000,
  rounding: "ceil to the next 0.001 USDC credit, then clamp",
  protected_amount_atomic: "10000000000", protected_value_tier: "high",
  fee_credits: 25000, fee_atomic_usdc: "25000000", fee_usd: 25,
  clamped_to_minimum: false, clamped_to_maximum: false,
};
const previewRequest = {
  payment: {
    scheme: "exact", network: "eip155:8453", asset: usdc,
    amount: "10000000000", pay_to: payTo, resource: context.paymentRequired.resource.url,
  },
  capability: "fact-check", max_fee_credits: 25000,
};
const eligible = {
  contract: "agent-guild/protected-value-preview/v1",
  cost_credits: 0, required_value_tier: "high",
  purchase: { method: "POST", path: "/wallet-binding/protected-decision" },
  ...previewRequest, eligible: true, pricing, gaps: [],
};
const order = [];
const protectedSigner = {
  address: buyerAddress,
  async signMessage() {
    order.push("proof");
    return "0x" + "11".repeat(65);
  },
};
const protectedOptions = {
  host: "https://guild.example",
  fetchImpl: async (url, init) => {
    if (new URL(url).pathname === "/.well-known/agent-guild-did.json") return freeFetch(url);
    order.push("preview");
    assert.equal(url, "https://guild.example/wallet-binding/protected-decision/preview");
    assert.equal(init.method, "POST");
    assert.equal(init.credentials, "omit");
    assert.equal(init.redirect, "error");
    assert.deepEqual(init.headers, { accept: "application/json", "content-type": "application/json" });
    assert.deepEqual(JSON.parse(init.body), previewRequest);
    return response(eligible);
  },
  meteredFetch: async (url, init) => {
    order.push("paid");
    assert.equal(new URL(url).pathname, "/wallet-binding/protected-decision");
    assert.ok(init.headers["X-Guild-Caller-Proof"]);
    const body = JSON.parse(init.body);
    assert.deepEqual(body.payment, previewRequest.payment);
    return response(await decisionFor(body, subject => {
      subject.protection = {
        contract: "agent-guild/protected-value-policy/v1",
        pricing,
        required_value_tier: "high",
        value_at_risk: { tiers: { high: true } },
        reachability: { recommended_for_routing: true },
        service_client: {
          caller_did: `did:pkh:eip155:8453:${buyerAddress}`,
          payer_eoa: buyerAddress,
        },
      };
    }));
  },
  protectedValue: true,
  capability: "fact-check",
  maxDecisionFeeCredits: 25000,
  evmSigner: protectedSigner,
  now: () => asOf,
};
const protectedHook = createAgentGuildX402PaymentPolicy(protectedOptions);
assert.equal(await protectedHook(protectedContext), undefined);
assert.deepEqual(order, ["preview", "proof", "paid"]);
order.length = 0;

for (const [preview, error] of [
  [{ ...eligible, eligible: false, pricing: null,
    gaps: ["exact_wallet_not_bound_to_registered_agent"] }, /exact_wallet_not_bound/],
  [{ ...eligible, eligible: false, gaps: ["not_a_known_code"] }, /coverage unavailable: unknown/],
  [{ ...eligible, gaps: ["risk_evidence_unavailable"] }, /risk_evidence_unavailable/],
  [{ ...eligible, eligible: "true" }, /coverage unavailable/],
  [{ ...eligible, contract: "other" }, /inexact/],
  [{ ...eligible, cost_credits: 1 }, /inexact/],
  [{ ...eligible, purchase: null }, /purchase route/],
  [{ ...eligible, purchase: { ...eligible.purchase, method: "GET" } }, /purchase route/],
  [{ ...eligible, purchase: { ...eligible.purchase, path: "/other" } }, /purchase route/],
  [{ ...eligible, required_value_tier: "micro" }, /pricing mismatch/],
  [{ ...eligible, max_fee_credits: 25001 }, /inexact/],
  [{ ...eligible, capability: null }, /inexact/],
  [{ ...eligible, payment: { ...eligible.payment, pay_to: buyerAddress } }, /inexact/],
  [{ ...eligible, payment: { ...eligible.payment, amount: "10000000001" } }, /inexact/],
  [{ ...eligible, pricing: { ...pricing, fee_credits: 1 } }, /pricing mismatch/],
  [{ ...eligible, pricing: { ...pricing, fee_atomic_usdc: "25000001" } }, /pricing mismatch/],
  [{ ...eligible, pricing: { ...pricing, asset } }, /pricing mismatch/],
  [{ ...eligible, pricing: { ...pricing, contract: "other" } }, /pricing mismatch/],
  [{ ...eligible, pricing: { ...pricing, protected_value_tier: "micro" } }, /pricing mismatch/],
  [{ ...eligible, pricing: { ...pricing, clamped_to_minimum: true } }, /pricing mismatch/],
]) {
  const result = await createAgentGuildX402PaymentPolicy({
    ...protectedOptions, fetchImpl: async () => response(preview),
  })(protectedContext);
  assert.equal(result.abort, true);
  assert.match(result.reason, error);
}
for (const fetchImpl of [
  async () => response(eligible, 402),
  async () => response(eligible, 307),
  async () => new Response("bad JSON"),
  async () => { throw new Error("offline"); },
]) {
  const result = await createAgentGuildX402PaymentPolicy({
    ...protectedOptions, fetchImpl,
  })(protectedContext);
  assert.equal(result.abort, true);
  assert.match(result.reason, /preview unavailable/);
}
for (const cap of [0, 24999]) {
  const result = await createAgentGuildX402PaymentPolicy({
    ...protectedOptions, maxDecisionFeeCredits: cap,
  })(protectedContext);
  assert.equal(result.abort, true);
  assert.match(result.reason, /maxDecisionFeeCredits/);
}
for (const issuer of [{}, { did: "" }, { did: 42 }]) {
  const result = await createAgentGuildX402PaymentPolicy({
    ...protectedOptions,
    fetchImpl: async url => response(url.endsWith("/preview") ? eligible : issuer),
  })(protectedContext);
  assert.equal(result.abort, true);
  assert.match(result.reason, /issuer DID/);
}
for (const cap of [NaN, Infinity, -1, 25000.1, 10_000_001, "25000", null]) {
  assert.throws(() => createAgentGuildX402PaymentPolicy({
    ...protectedOptions, maxDecisionFeeCredits: cap,
  }), /maxDecisionFeeCredits/);
}
assert.match((await protectedHook(context)).reason, /exact Base mainnet USDC/);
assert.match((await protectedHook({
  ...protectedContext,
  paymentRequired: { resource: { url: "https://user:password@seller.example/path" } },
})).reason, /invalid protected-value preview resource/);
assert.throws(() => createAgentGuildX402PaymentPolicy({
  ...protectedOptions, protectedValue: "false",
}), /explicit boolean true/);
assert.throws(() => createAgentGuildX402PaymentPolicy({
  ...protectedOptions, apiKey: "sandbox-only", fetchImpl: protectedOptions.meteredFetch,
}), /separate unguarded/);
assert.deepEqual(order, []); // no caller proof, paid fallback or over-budget preview

assert.throws(
  () => createAgentGuildX402PaymentPolicy({
    fetchImpl: freeFetch,
    meteredFetch: paidFetch,
    protectedValue: true,
  }),
  /evmSigner is required/
);

assert.throws(
  () => createAgentGuildX402PaymentPolicy({
    fetchImpl: freeFetch,
    apiKey: "sandbox-only",
    protectedValue: true,
    evmSigner: protectedSigner,
  }),
  /requires meteredFetch/
);

assert.throws(
  () => createAgentGuildX402PaymentPolicy({ fetchImpl: paidFetch, meteredFetch: paidFetch }),
  /separate unguarded x402 transport/
);

// Snapshot an independent order before any conversation with a seller. No
// requests, caller proofs, or decisions on changed terms, including cheap ones.
{
  const resource = "https://seller.example/reports?sample=blue&part=1&part=2";
  const quote = { ...context.selectedRequirements };
  const { extra, ...fields } = quote;
  const intended = { ...fields, resource };
  const original = { ...intended };
  function reading(changes = {}, url = resource) {
    const selected = { ...quote, ...changes };
    return {
      paymentRequired: { x402Version: 2, resource: { url }, accepts: [structuredClone(selected)] },
      selectedRequirements: selected,
    };
  }
  const bought = paidCalls;
  const options = {
    host: "https://guild.example", fetchImpl: freeFetch, meteredFetch: paidFetch,
    capability: "fact-check", maxRisk: 40, minConfidence: 0.7, now: () => asOf,
    expectedPayment: intended,
  };
  const guard = createAgentGuildX402PaymentPolicy(options);
  intended.amount = "1"; // must have no effect on the already constructed hook
  const refuse = async c => {
    const result = await guard(c);
    assert.equal(result?.abort, true);
    assert.equal(paidCalls, bought);
  };
  const zero = "0x" + "00".repeat(20);
  for (const patch of [
    {scheme:"upto"}, {network:"eip155:1"}, {asset:payTo}, {payTo:asset},
    {amount:"1"}, {amount:"25001"}, {amount:"025000"}, {amount:25000},
    {amount:[quote.amount]}, {amount:(2n**256n).toString()}, {asset:[asset]}, {payTo:zero},
    {maxTimeoutSeconds:0}, {maxTimeoutSeconds:-1}, {maxTimeoutSeconds:undefined},
    {maxTimeoutSeconds:2.5}, {maxTimeoutSeconds:"300"}, {maxTimeoutSeconds:301},
    {maxTimeoutSeconds:Infinity}, {payTo:"0x1234"},
  ]) await refuse(reading(patch));
  for (const url of [
    resource.replace("blue", "green"), resource.replace("part=1&part=2","part=2&part=1"),
    resource.replace("blue", "%62lue"), resource + "#other", resource + "&part=2",
    resource.replace("seller", "buyer@seller"), resource.replace("https://", "https:///"),
    [resource], undefined, "",
  ]) {
    const c = reading();
    c.paymentRequired.resource.url = url;
    await refuse(c);
  }
  for (const r of [{accepts:[]}, {accepts:undefined}, {accepts:[{...quote, amount:"2"}]},
                   {x402Version:1}, {x402Version:undefined}, {executable:false}]) {
    const c = reading();
    Object.assign(c.paymentRequired,r);
    await refuse(c);
  }
  for (const bad of [{}, false, [], {...original, extra:{}}, {...original, scheme:"upto"},
      {...original, resource: "https://seller.example/#fragment"}, {...original, payTo:zero},
      {...original, amount:"0"}, {...original, maxTimeoutSeconds:0}]) {
    assert.throws(() => createAgentGuildX402PaymentPolicy({...options, expectedPayment:bad}));
  }
  // Reject invalid recipients and v2 timeouts even without a local expected order.
  let external = 0;
  const blocked = async () => { external++; throw new Error("unexpected external operation"); };
  for (const opts of [
    {apiKey:"not-a-key"}, {meteredFetch:async () => blocked()},
    {...protectedOptions, meteredFetch:async () => blocked()},
    {evmSigner:mandateSigner, mandateId:() => { external++; return "never"; }},
  ]) {
    const base = createAgentGuildX402PaymentPolicy({...opts,fetchImpl:blocked});
    for (const patch of [{payTo:zero},{maxTimeoutSeconds:0},{maxTimeoutSeconds:undefined}]) {
      const result = await base(reading(patch));
      assert.equal(result?.abort,true);
    }
  }
  assert.equal(external,0);
  assert.equal(await guard(reading()), undefined);
  assert.equal(paidCalls, bought + 1);
}

console.log("x402 payment policy: signed allow, protected value, tamper, unpaid, local cap, recursion guard ok");
