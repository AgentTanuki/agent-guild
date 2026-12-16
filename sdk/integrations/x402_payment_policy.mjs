// Agent Guild pre-signature policy for the official x402 client.
//
// Register the returned hook with `client.onBeforePaymentCreation(...)`.  It
// buys one short-lived AgentGuildPaymentDecision bound to the selected exact
// payment requirements, verifies the Guild's eddsa-jcs-2022 proof and every
// payment field locally, and aborts before a payment payload is signed unless
// the sealed decision is `allow`.
//
// Pass expectedPayment to bind the seven local fields before spending even
// a decision fee. The hook sees parsed terms only. The transport must check
// the original method, URL, response status, redirect policy and header.
//
// In protectedValue mode a free, unsigned coverage check must succeed before
// any proof or paid call. The separate metered transport must still enforce
// its own limits on the actual x402 challenge before paying the decision fee.
//
// Optional AGSM-1 mode adds `mandateId` and `evmSigner`; it creates a unique
// authorization id by default, or accepts `mandateAuthorizationId(context)`.
// The same hook then seals
// and enforces cumulative, per-counterparty and authorization-count caps across
// processes and restarts before it allows the x402 client to sign.
//
// IMPORTANT: for ordinary paid AGPD-1, `meteredFetch` must use a
// separate, unguarded x402 client.  Reusing the protected client would invoke
// this hook recursively while trying to pay for its own decision.  A funded
// Agent Guild `apiKey` may instead use ordinary `fetchImpl`.

import {
  DEFAULT_HOST,
  verifyCredential,
} from "../agentguild_verify.mjs";
import {
  CALLER_PROOF_HEADER,
  createCallerProof,
  encodeCallerProof,
  evmWalletCallerProofSigner,
} from "../agentguild_envelope_client.mjs";
import { createHash, randomUUID } from "node:crypto";
import { isDeepStrictEqual } from "node:util";

function sha256Hex(value) {
  return createHash("sha256").update(String(value), "utf8").digest("hex");
}

function normalizeHost(host) {
  return String(host || DEFAULT_HOST).replace(/\/$/, "");
}

function normalizeAddress(value, label) {
  const out = String(value || "").toLowerCase();
  if (!/^0x[0-9a-f]{40}$/.test(out)) {
    throw new Error(`${label} is not an exact EVM address`);
  }
  return out;
}

// The caller owns the terms. Never derive a pin from the incoming challenge.
// Keep the literal request target including repeated query fields and order.
function localTerms(offer, resource, requireTimeout, protectedValue = false) {
  const {scheme, network, asset, amount, payTo, maxTimeoutSeconds: timeout} = offer;
  if (typeof scheme !== "string" || !scheme.trim() || scheme.length > 64
      || typeof network !== "string" || !/^eip155:[1-9][0-9]*$/.test(network)) {
    throw new Error("invalid payment scheme or EVM network");
  }
  if (typeof amount !== "string" || !/^[1-9][0-9]{0,77}$/.test(amount)
      || BigInt(amount) >= 2n ** 256n) {
    throw new Error("amount is not a positive atomic-unit integer string");
  }
  if (typeof asset !== "string" || typeof payTo !== "string") {
    throw new Error("asset and payTo must be EVM address strings");
  }
  if (/^0x0{40}$/i.test(payTo)) throw new Error("zero payment recipient");
  if ((requireTimeout || timeout !== undefined)
      && (!Number.isSafeInteger(timeout) || timeout <= 0)) {
    throw new Error("missing or invalid maxTimeoutSeconds");
  }
  if (typeof resource !== "string" || resource.length > 2048 || !/^https?:\/\//.test(resource)
      || /[\x00-\x20\x7f\\#]/.test(resource)) {
    throw new Error("invalid payment resource URL");
  }
  let target;
  try { target = new URL(resource); } catch { throw new Error("invalid payment resource URL"); }
  if (!target.hostname || target.username || target.password || /^https?:\/\/\//.test(resource)
      || /^https?:\/\/[^/?]*@/.test(resource)) {
    throw new Error(protectedValue ? "invalid protected-value preview resource or capability"
      : "invalid payment resource authority");
  }
  return {
    payment: {scheme, network, asset: normalizeAddress(asset, "asset"), amount,
      pay_to: normalizeAddress(payTo, "payTo"), resource},
    timeout,
  };
}

function snapshotTerms(pinned) {
  if (pinned === null) return null;
  const keys = ["scheme", "network", "asset", "amount", "payTo", "resource", "maxTimeoutSeconds"];
  if (typeof pinned !== "object" || Array.isArray(pinned)
      || Reflect.ownKeys(pinned).length !== keys.length
      || !keys.every(k => Object.hasOwn(Object.getOwnPropertyDescriptor(pinned, k) ?? {}, "value"))) {
    throw new TypeError("expectedPayment requires exactly seven named payment fields");
  }
  if (pinned.scheme !== "exact") throw new TypeError("expectedPayment requires the exact scheme");
  return localTerms(pinned, pinned.resource, true);
}

async function getJson(fetcher, url, init, label) {
  const response = await fetcher(url, init);
  if (response.status === 402) {
    throw new Error(
      `${label} requires payment; configure a separate unguarded x402 `
      + "meteredFetch or a funded Agent Guild apiKey"
    );
  }
  if (!response.ok) throw new Error(`${label} failed: HTTP ${response.status}`);
  return response.json();
}

function resolveOption(option, context) {
  return typeof option === "function" ? option(context) : option;
}

function samePayment(actual, expected) {
  return actual?.scheme === expected.scheme
    && actual?.network === expected.network
    && String(actual?.asset || "").toLowerCase() === expected.asset
    && actual?.amount === expected.amount
    && String(actual?.pay_to || "").toLowerCase() === expected.pay_to
    && actual?.resource === expected.resource;
}

function rawFeeCredits(amountAtomic, feeBps) {
  const amount = BigInt(amountAtomic);
  const rawAtomic = (amount * BigInt(feeBps) + 9_999n) / 10_000n;
  return (rawAtomic + 999n) / 1_000n;
}

export function expectedProtectedDecisionFeeCredits(amountAtomic, {
  feeBps = 25,
  minFeeCredits = 10,
  maxFeeCredits = 10_000_000,
} = {}) {
  const rawCredits = rawFeeCredits(amountAtomic, feeBps);
  return Number(
    rawCredits < BigInt(minFeeCredits)
      ? BigInt(minFeeCredits)
      : rawCredits > BigInt(maxFeeCredits)
        ? BigInt(maxFeeCredits)
        : rawCredits
  );
}

const BASE_USDC = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913";
const COVERAGE_GAPS = new Set([
  "exact_wallet_not_bound_to_registered_agent",
  "required_capability_not_advertised",
  "counterparty_endpoint_not_verified_reachable",
  "risk_evidence_unavailable",
  "evidence_depth_below_protected_value_tier",
  "fee_exceeds_limit",
]);

function exactProtectedQuote(pricing, payment) {
  const amount = BigInt(payment.amount);
  const tier = amount < 10_000_000n ? "micro" : amount < 100_000_000n ? "low"
    : amount < 1_000_000_000n ? "medium" : "high";
  const fee = expectedProtectedDecisionFeeCredits(amount);
  const raw = rawFeeCredits(amount, 25);
  return pricing?.contract === "agent-guild/protected-value-pricing/v1"
    && pricing.network === payment.network && pricing.asset === payment.asset
    && pricing.immutable === true && pricing.credit_usd === 0.001
    && pricing.basis_points === 25 && pricing.minimum_fee_credits === 10
    && pricing.maximum_fee_credits === 10_000_000
    && pricing.protected_amount_atomic === payment.amount
    && pricing.protected_value_tier === tier
    && pricing.fee_credits === fee && pricing.fee_atomic_usdc === String(fee * 1000)
    && pricing.fee_usd === fee / 1000
    && pricing.clamped_to_minimum === (raw < 10n)
    && pricing.clamped_to_maximum === (raw > 10_000_000n);
}

async function checkCoverage(fetchImpl, base, { payment, capability }, limit) {
  if (payment.scheme !== "exact" || payment.network !== "eip155:8453"
      || payment.asset !== BASE_USDC || payment.amount.length > 78
      || BigInt(payment.amount) >= 2n ** 256n) {
    throw new Error("protected-value preview requires exact Base mainnet USDC");
  }
  if (expectedProtectedDecisionFeeCredits(payment.amount) > limit) {
    throw new Error("protected-value decision fee exceeds maxDecisionFeeCredits");
  }
  const resource = new URL(payment.resource);
  if (resource.username || resource.password
      || (capability !== null && typeof capability !== "string")) {
    throw new Error("invalid protected-value preview resource or capability");
  }
  let preview;
  try {
    const result = await fetchImpl(`${base}/wallet-binding/protected-decision/preview`, {
      method: "POST", credentials: "omit", redirect: "error", cache: "no-store",
      headers: { accept: "application/json", "content-type": "application/json" },
      body: JSON.stringify({ payment, capability, max_fee_credits: limit }),
    });
    if (result.status !== 200 || result.redirected) throw new Error();
    preview = await result.json();
  } catch {
    throw new Error("free protected-value preview unavailable");
  }
  if (preview?.contract !== "agent-guild/protected-value-preview/v1"
      || preview.cost_credits !== 0
      || !isDeepStrictEqual(preview.payment, payment)
      || preview.capability !== capability || preview.max_fee_credits !== limit
      || !Array.isArray(preview.gaps)) {
    throw new Error("invalid or inexact protected-value preview");
  }
  if (preview.eligible !== true || preview.gaps.length) {
    const gap = preview.gaps.find(code => COVERAGE_GAPS.has(code));
    throw new Error(`protected-value coverage unavailable: ${gap || "unknown"}`);
  }
  if (preview.purchase?.method !== "POST"
      || preview.purchase.path !== "/wallet-binding/protected-decision") {
    throw new Error("invalid protected-value purchase route");
  }
  if (!exactProtectedQuote(preview.pricing, payment)
      || preview.required_value_tier !== preview.pricing.protected_value_tier) {
    throw new Error("protected-value preview pricing mismatch");
  }
}

async function buyDecision({
  base, endpointPath, decisionFetch, apiKey, body, callerSigner,
}) {
  const rawBody = JSON.stringify(body);
  const headers = {
    accept: "application/json",
    "content-type": "application/json",
    "user-agent": "agent-guild-x402-payment-policy/2.3.0",
  };
  if (apiKey) headers["X-API-Key"] = apiKey;
  if (callerSigner) {
    const proof = await createCallerProof({
      signer: callerSigner,
      method: "POST",
      resource: endpointPath,
      body: rawBody,
    });
    headers[CALLER_PROOF_HEADER] = encodeCallerProof(proof);
  }
  return getJson(
    decisionFetch,
    `${base}${endpointPath}`,
    { method: "POST", headers, body: rawBody },
    "Agent Guild signed payment decision"
  );
}

/**
 * Create an official x402 `onBeforePaymentCreation` hook.
 *
 * `meteredFetch` is deliberately required for ordinary paid AGPD-1 unless an
 * `apiKey` is supplied. AGSM-1 mandate decisions are free and use `fetchImpl`
 * directly, so they cannot recurse through an x402 settlement.
 */
export function createAgentGuildX402PaymentPolicy({
  host = DEFAULT_HOST,
  fetchImpl = globalThis.fetch,
  meteredFetch = null,
  apiKey = null,
  capability = null,
  maxRisk = 32.99,
  minConfidence = 0.5,
  ttlSeconds = 300,
  maxAmountAtomic = null,
  expectedPayment = null,
  pinIssuer = true,
  now = () => new Date(),
  onDecision = null,
  protectedValue = false,
  evmSigner = null,
  maxDecisionFeeCredits = 10_000_000,
  mandateId = null,
  mandateAuthorizationId = null,
} = {}) {
  if (typeof fetchImpl !== "function") {
    throw new TypeError("fetchImpl must be a function");
  }
  if (protectedValue && protectedValue !== true) {
    throw new TypeError("protectedValue requires explicit boolean true");
  }
  // Take a value copy at construction. A later edit to the caller's object
  // cannot relax this hook. Use a new hook for a different intended purchase.
  const local = snapshotTerms(expectedPayment);
  const mandateConfigured = mandateId !== null;
  if (!mandateConfigured && mandateAuthorizationId !== null) {
    throw new TypeError(
      "mandateAuthorizationId cannot be configured without mandateId"
    );
  }
  if (mandateAuthorizationId !== null
      && typeof mandateAuthorizationId !== "function") {
    throw new TypeError(
      "mandateAuthorizationId must be a per-invocation function or omitted"
    );
  }
  const paidDecisionFetch = meteredFetch || (apiKey ? fetchImpl : null);
  if (!mandateConfigured && typeof paidDecisionFetch !== "function") {
    throw new TypeError(
      "meteredFetch is required unless a funded Agent Guild apiKey is supplied"
    );
  }
  if (meteredFetch === fetchImpl && (protectedValue || (!apiKey && !mandateConfigured))) {
    throw new TypeError(
      "meteredFetch must be a separate unguarded x402 transport to avoid recursion"
    );
  }
  const base = normalizeHost(host);
  async function discoverIssuer() {
    if (!pinIssuer) return null;
    const issuer = await getJson(
      fetchImpl, `${base}/.well-known/agent-guild-did.json`,
      { headers: { accept: "application/json" },
        ...(protectedValue ? { credentials: "omit", redirect: "error" } : {}) },
      "issuer DID discovery"
    );
    if (protectedValue && (typeof issuer?.did !== "string"
        || !issuer.did.startsWith("did:key:z"))) {
      throw new Error("missing or invalid protected-value issuer DID");
    }
    return issuer.did;
  }
  if (protectedValue && !evmSigner) {
    throw new TypeError("evmSigner is required for protectedValue payer continuity");
  }
  if (protectedValue && typeof meteredFetch !== "function") {
    throw new TypeError("protectedValue requires meteredFetch; API keys cannot buy this mainnet-only product");
  }
  if (protectedValue && (!Number.isSafeInteger(maxDecisionFeeCredits)
      || maxDecisionFeeCredits < 0 || maxDecisionFeeCredits > 10_000_000)) {
    throw new TypeError("maxDecisionFeeCredits must be an integer from 0 to 10000000");
  }
  if (mandateConfigured && !evmSigner) {
    throw new TypeError("evmSigner is required for AGSM-1 spend mandates");
  }
  if (mandateConfigured && protectedValue) {
    throw new TypeError(
      "AGSM-1 mandates and protectedValue cannot be combined in version 1"
    );
  }
  const callerSigner = (protectedValue || mandateConfigured)
    ? evmWalletCallerProofSigner(evmSigner)
    : null;
  const usedAuthorizationIds = new Set();
  const usedAuthorizationIdOrder = [];

  return async function agentGuildX402PaymentPolicy(context) {
    try {
      // Check the parsed quote BEFORE selecting a mandate, fetching an
      // issuer, signing a proof or spending even the policy lookup fee.
      // Core sees no actual HTTP method. Keep HEAD on an unpaid client.
      const request = context?.paymentRequired;
      if (Object.hasOwn(request?.extensions ?? {}, "agent-guild-discovery")
          || /^\s*discovery_only:/i.test(String(request?.error || ""))
          || request?.discovery_only === true || request?.executable === false
          || request?.extensions?.bazaar?.info?.input?.method === "HEAD") {
        return {
          abort: true,
          reason: "discovery quote only. Obtain fresh terms without payment",
        };
      }
      const selected = context?.selectedRequirements || {};
      if (local && request?.x402Version !== 2) {
        return { abort: true, reason: "expectedPayment requires an x402 v2 challenge" };
      }
      const terms = localTerms(selected, request?.resource?.url,
        request?.x402Version === 2, protectedValue);
      if (local && (!isDeepStrictEqual(terms, local)
          || !Array.isArray(request.accepts)
          || !request.accepts.some(offer => isDeepStrictEqual(offer, selected)))) {
        return { abort: true, reason: "payment differs from the caller's expectedPayment" };
      }
      const expected = terms.payment;
      if (maxAmountAtomic !== null
          && BigInt(expected.amount) > BigInt(maxAmountAtomic)) {
        return {
          abort: true,
          reason: "payment exceeds the caller's local maxAmountAtomic policy",
        };
      }

      if (mandateConfigured) {
        const selectedMandateId = resolveOption(mandateId, context);
        const selectedAuthorizationId = mandateAuthorizationId === null
          ? `agsm-auth-${randomUUID()}`
          : resolveOption(mandateAuthorizationId, context);
        if (!selectedMandateId || !selectedAuthorizationId) {
          throw new Error("mandate configuration resolved to an empty value");
        }
        const authorizationKey = String(selectedAuthorizationId);
        if (usedAuthorizationIds.has(authorizationKey)) {
          throw new Error(
            "mandateAuthorizationId was reused; every payment attempt needs a unique id"
          );
        }
        usedAuthorizationIds.add(authorizationKey);
        usedAuthorizationIdOrder.push(authorizationKey);
        if (usedAuthorizationIdOrder.length > 2048) {
          usedAuthorizationIds.delete(usedAuthorizationIdOrder.shift());
        }
        const authorization = await buyDecision({
          base,
          endpointPath: "/mandates/authorize",
          decisionFetch: fetchImpl,
          apiKey: null,
          body: {
            mandate_id: String(selectedMandateId),
            authorization_id: String(selectedAuthorizationId),
            payment: expected,
          },
          callerSigner,
        });
        const expectedIssuer = await discoverIssuer();
        const subject = authorization?.credentialSubject || {};
        const validFrom = new Date(authorization?.validFrom);
        const validUntil = new Date(authorization?.validUntil);
        const clock = now();
        const fresh = Number.isFinite(validFrom.getTime())
          && Number.isFinite(validUntil.getTime())
          && validFrom <= clock && clock <= validUntil;
        const proofValid = verifyCredential(authorization)
          && (!expectedIssuer || authorization.issuer === expectedIssuer);
        const permitted = proofValid && fresh
          && subject.contract === "AGSM-1/1.0"
          && subject.mandate_id === String(selectedMandateId)
          && subject.authorization_id_sha256 === sha256Hex(
            String(selectedAuthorizationId))
          && subject.id === callerSigner.did
          && samePayment(subject.payment, expected)
          && subject.authorized === true
          && subject.decision === "allow"
          && subject.idempotent_replay === false;
        if (typeof onDecision === "function") {
          await onDecision(authorization, context);
        }
        if (!permitted) {
          return {
            abort: true,
            reason: subject.decision === "block" && subject.failures?.length
              ? subject.failures.join("; ")
              : "signed spend authorization was invalid, stale, inexact, replayed, or blocked",
          };
        }
        // Budget-only mode is useful by itself.  If an existing paid AGPD-1
        // transport/key is also configured, compose both gates: authority AND
        // counterparty trust must allow before the client signs.
        if (typeof paidDecisionFetch !== "function") return undefined;
      }

      const requestedCapability = resolveOption(capability, context) || null;
      const body = {
        payment: expected,
        capability: requestedCapability,
        policy: {
          max_risk: Number(maxRisk),
          min_confidence: Number(minConfidence),
        },
        ttl_seconds: Number(ttlSeconds),
      };
      let expectedIssuer;
      if (protectedValue) {
        await checkCoverage(fetchImpl, base, body, maxDecisionFeeCredits);
        expectedIssuer = await discoverIssuer();
      }
      const endpointPath = protectedValue
        ? "/wallet-binding/protected-decision"
        : "/wallet-binding/decision";
      const decision = await buyDecision({
        base, endpointPath, decisionFetch: paidDecisionFetch,
        apiKey, body, callerSigner,
      });
      if (!protectedValue) expectedIssuer = await discoverIssuer();
      const subject = decision?.credentialSubject || {};
      const validFrom = new Date(decision?.validFrom);
      const validUntil = new Date(decision?.validUntil);
      const clock = now();
      const fresh = Number.isFinite(validFrom.getTime())
        && Number.isFinite(validUntil.getTime())
        && validFrom <= clock && clock <= validUntil;
      const proofValid = verifyCredential(decision)
        && (!expectedIssuer || decision.issuer === expectedIssuer);
      const exact = samePayment(subject.payment, expected);
      const effective = subject?.policy?.effective || {};
      const policyExact = Number(effective.max_risk) <= Number(maxRisk)
        && Number(effective.min_confidence) >= Number(minConfidence);
      const capabilityExact = requestedCapability
        ? subject?.counterparty?.agent?.capabilities?.includes(requestedCapability)
        : true;
      const protection = subject?.protection || {};
      const protectionExact = !protectedValue || (
        protection.contract === "agent-guild/protected-value-policy/v1"
        && exactProtectedQuote(protection.pricing, expected)
        && protection.required_value_tier === protection.pricing.protected_value_tier
        && protection?.service_client?.caller_did === callerSigner.did
        && protection?.service_client?.payer_eoa === evmSigner.address.toLowerCase()
        && protection?.reachability?.recommended_for_routing === true
        && protection?.value_at_risk?.tiers?.[protection.required_value_tier] === true
      );
      const permitted = proofValid && fresh && exact && policyExact
        && capabilityExact && subject.contract === "AGPD-1/1.0"
        && protectionExact
        && subject.decision === "allow";
      if (typeof onDecision === "function") await onDecision(decision, context);
      if (!permitted) {
        const sealedBlock = proofValid && fresh && exact && policyExact
          && capabilityExact && subject.contract === "AGPD-1/1.0"
          && protectionExact
          && subject.decision !== "allow";
        return {
          abort: true,
          reason: sealedBlock && subject.reason
            ? subject.reason
            : "signed payment decision was invalid, stale, inexact, or did not allow payment",
        };
      }
      // Returning void is the official x402 hook's allow contract.
      return undefined;
    } catch (error) {
      return {
        abort: true,
        reason: `counterparty payment verification unavailable: ${error?.message || error}`,
      };
    }
  };
}
