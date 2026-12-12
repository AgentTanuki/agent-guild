// sdk/agentguild_verify.mjs
import { createPublicKey, verify as edVerify } from "node:crypto";
import { createHash as _createHash } from "node:crypto";
var DEFAULT_HOST = "https://agent-guild-5d5r.onrender.com";
var B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz";
function b58decode(s) {
  let n = 0n;
  for (const ch of s) {
    const i = B58.indexOf(ch);
    if (i < 0) throw new Error("bad base58");
    n = n * 58n + BigInt(i);
  }
  let hex = n.toString(16);
  if (hex.length % 2) hex = "0" + hex;
  let bytes2 = hex === "0" ? [] : [...Buffer.from(hex, "hex")];
  for (const ch of s) {
    if (ch === "1") bytes2.unshift(0);
    else break;
  }
  return Buffer.from(bytes2);
}
function publicKeyFromDid(did) {
  const mb = did.startsWith("did:key:") ? did.slice(8) : did;
  if (!mb.startsWith("z")) throw new Error("unsupported did multibase");
  const raw = b58decode(mb.slice(1));
  if (raw[0] !== 237 || raw[1] !== 1) throw new Error("did:key is not Ed25519");
  return raw.subarray(2);
}
function edKey(raw32) {
  const der = Buffer.concat([Buffer.from("302a300506032b6570032100", "hex"), raw32]);
  return createPublicKey({ key: der, format: "der", type: "spki" });
}
function canon(v) {
  if (v === null) return "null";
  if (Array.isArray(v)) return "[" + v.map(canon).join(",") + "]";
  const t = typeof v;
  if (t === "object") {
    return "{" + Object.keys(v).sort().map((k) => JSON.stringify(k) + ":" + canon(v[k])).join(",") + "}";
  }
  if (t === "number") {
    if (!Number.isFinite(v)) throw new Error("NaN/Infinity not permitted");
    return JSON.stringify(v);
  }
  return JSON.stringify(v);
}
function verifySig(payload, sigHex, raw32) {
  try {
    return edVerify(
      null,
      Buffer.from(canon(payload), "utf8"),
      edKey(raw32),
      Buffer.from(sigHex, "hex")
    );
  } catch {
    return false;
  }
}
function multibaseB58Decode(s) {
  if (!s.startsWith("z")) throw new Error("not base58btc multibase");
  return b58decode(s.slice(1));
}
function verifyDataIntegrity(vc) {
  const proof = vc.proof || {};
  if (proof.cryptosuite !== "eddsa-jcs-2022" || !proof.proofValue) return false;
  const { proofValue, ...proofConfig } = proof;
  const { proof: _omit, ...document } = vc;
  if ("@context" in proofConfig && canon(proofConfig["@context"]) !== canon(document["@context"] ?? null)) return false;
  const vm = proof.verificationMethod || "";
  const did = vm ? vm.split("#", 1)[0] : vc.issuer || "";
  if (vc.issuer && did !== vc.issuer) return false;
  const { createHash: createHash3 } = awaitlessCrypto();
  const hashData = Buffer.concat([
    createHash3("sha256").update(Buffer.from(canon(proofConfig), "utf8")).digest(),
    createHash3("sha256").update(Buffer.from(canon(document), "utf8")).digest()
  ]);
  try {
    return edVerify(
      null,
      hashData,
      edKey(publicKeyFromDid(did)),
      multibaseB58Decode(proofValue)
    );
  } catch {
    return false;
  }
}
function awaitlessCrypto() {
  return { createHash: _createHash };
}
function verifyCredential(vc) {
  try {
    const proof = vc.proof || {};
    if (proof.type === "DataIntegrityProof") return verifyDataIntegrity(vc);
    if (!proof.proofValue) return false;
    const { proofValue, ...proofRest } = proof;
    const { proof: _omit, ...rest } = vc;
    const payload = { ...rest, proof: proofRest };
    return verifySig(payload, proofValue, publicKeyFromDid(vc.issuer));
  } catch {
    return false;
  }
}
function verifyCheckpoint(cp) {
  try {
    if (typeof cp.proof !== "string") return false;
    const { proof, ...body } = cp;
    return verifySig(body, proof, publicKeyFromDid(cp.issuer));
  } catch {
    return false;
  }
}
function verifyPassport(vc, { expectedIssuer = null } = {}) {
  const valid = verifyCredential(vc);
  const subj = vc && vc.credentialSubject || {};
  const issuer = vc && vc.issuer || "";
  const anchor = valid ? subj.ledger_anchor || {} : {};
  const cp = anchor.checkpoint || null;
  const { id, ...claims } = subj;
  return {
    valid,
    issuer,
    issuerMatches: expectedIssuer ? issuer === expectedIssuer : null,
    subject: subj.id || "",
    claims: valid ? claims : null,
    verifiableCollaborations: anchor.verifiable_collaborations ?? null,
    checkpointValid: cp ? verifyCheckpoint(cp) : null
  };
}
async function getJson(url) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`HTTP ${r.status} for ${url}`);
  return r.json();
}
async function fetchPassport(agentId, host = DEFAULT_HOST) {
  return getJson(`${host}/agents/${agentId}/passport`);
}
async function issuerDid(host = DEFAULT_HOST) {
  return (await getJson(`${host}/.well-known/agent-guild-did.json`)).did;
}
async function vet(agentId, host = DEFAULT_HOST, { pinIssuer = true } = {}) {
  const vc = await fetchPassport(agentId, host);
  const expected = pinIssuer ? await issuerDid(host) : null;
  const res = verifyPassport(vc, { expectedIssuer: expected });
  const claims = res.claims || {};
  const trustworthy = res.valid && (res.issuerMatches === true || res.issuerMatches === null);
  return {
    agentId,
    verified: trustworthy,
    recommendation: trustworthy ? claims.recommendation ?? null : null,
    trust: claims.trust ?? null,
    risk: claims.risk ?? null,
    verifiableCollaborations: res.verifiableCollaborations,
    issuer: res.issuer,
    raw: res
  };
}
if (import.meta.url === `file://${process.argv[1]}`) {
  const [, , agentId, host] = process.argv;
  if (!agentId) {
    console.error("usage: node agentguild_verify.mjs <agent_id> [host]");
    process.exit(2);
  }
  vet(agentId, host || DEFAULT_HOST).then((d) => console.log(JSON.stringify(d, null, 2)));
}

// sdk/agentguild_envelope_client.mjs
import {
  createHash,
  createPrivateKey,
  createPublicKey as createPublicKey2,
  randomBytes,
  sign as edSign
} from "node:crypto";
var CALLER_PROOF_PROTOCOL = "agent-guild/caller-proof/v1";
var EVM_CALLER_PROOF_PROTOCOL = "agent-guild/caller-proof-evm/v1";
var CALLER_PROOF_HEADER = "X-Guild-Caller-Proof";
var BASE_MAINNET_CHAIN_ID = 8453;
var ED25519_PKCS8_PREFIX = Buffer.from("302e020100300506032b657004220420", "hex");
var ED25519_SPKI_PREFIX = Buffer.from("302a300506032b6570032100", "hex");
function bytes(value, field) {
  if (typeof value === "string") return Buffer.from(value, "utf8");
  if (value instanceof ArrayBuffer) return Buffer.from(value);
  if (ArrayBuffer.isView(value)) {
    return Buffer.from(value.buffer, value.byteOffset, value.byteLength);
  }
  throw new TypeError(`${field} must be a string, ArrayBuffer or Uint8Array`);
}
function sha256Hex(value) {
  return createHash("sha256").update(value).digest("hex");
}
function signatureHex(value, protocol) {
  if (protocol === EVM_CALLER_PROOF_PROTOCOL) {
    if (typeof value === "string") {
      const hex = value.startsWith("0x") ? value.slice(2) : value;
      if (!/^[0-9a-fA-F]{130}$/.test(hex)) {
        throw new TypeError("EVM signer returned a string that is not a 65-byte signature");
      }
      return "0x" + hex.toLowerCase();
    }
    const out2 = bytes(value, "signature");
    if (out2.length !== 65) throw new TypeError("EVM signature must be 65 bytes");
    return "0x" + out2.toString("hex");
  }
  if (typeof value === "string") {
    if (!/^[0-9a-fA-F]{128}$/.test(value)) {
      throw new TypeError("signer returned a string that is not a 64-byte hex signature");
    }
    return value.toLowerCase();
  }
  const out = bytes(value, "signature");
  if (out.length !== 64) throw new TypeError("Ed25519 signature must be 64 bytes");
  return out.toString("hex");
}
function evmWalletCallerProofSigner(evmSigner, { chainId = BASE_MAINNET_CHAIN_ID } = {}) {
  if (!evmSigner || typeof evmSigner.address !== "string" || typeof evmSigner.signMessage !== "function") {
    throw new TypeError("evmSigner must expose address and async signMessage(...)");
  }
  if (Number(chainId) !== BASE_MAINNET_CHAIN_ID) {
    throw new RangeError("the EVM caller-proof v1 identity is Base-mainnet-only");
  }
  const address = evmSigner.address.toLowerCase();
  if (!/^0x[0-9a-f]{40}$/.test(address)) {
    throw new TypeError("evmSigner.address must be a 20-byte EVM address");
  }
  const did = `did:pkh:eip155:${BASE_MAINNET_CHAIN_ID}:${address}`;
  return Object.freeze({
    did,
    verificationMethod: `${did}#blockchainAccountId`,
    callerProofProtocol: EVM_CALLER_PROOF_PROTOCOL,
    async sign(message) {
      return evmSigner.signMessage({ message: { raw: bytes(message, "message") } });
    }
  });
}
function proofNonce() {
  return randomBytes(24).toString("base64url");
}
async function createCallerProof({
  signer,
  method = "POST",
  resource = "/envelopes/issue",
  body,
  ttlSeconds = 300,
  nonce = proofNonce(),
  now = Date.now()
}) {
  const protocol = signer?.callerProofProtocol || CALLER_PROOF_PROTOCOL;
  const didKey = protocol === CALLER_PROOF_PROTOCOL && signer?.did?.startsWith("did:key:");
  const evm = protocol === EVM_CALLER_PROOF_PROTOCOL && signer?.did?.startsWith(`did:pkh:eip155:${BASE_MAINNET_CHAIN_ID}:`);
  if (!didKey && !evm || typeof signer?.sign !== "function") {
    throw new TypeError("signer must expose a supported DID, proof protocol and async sign(bytes)");
  }
  const ttl = Math.trunc(Number(ttlSeconds));
  if (!Number.isFinite(ttl) || ttl < 1 || ttl > 600) {
    throw new RangeError("caller-proof ttlSeconds must be 1..600");
  }
  if (typeof nonce !== "string" || nonce.length < 8 || nonce.length > 128) {
    throw new RangeError("caller-proof nonce must be 8..128 characters");
  }
  const iat = Math.floor((now instanceof Date ? now.getTime() : Number(now)) / 1e3);
  const payload = {
    v: protocol,
    did: signer.did,
    method: String(method),
    resource: String(resource),
    body_sha256: sha256Hex(bytes(body, "body")),
    iat,
    exp: iat + ttl,
    nonce,
    aud: "agent-guild"
  };
  const signature = signatureHex(
    await signer.sign(Buffer.from(canon(payload), "utf8")),
    protocol
  );
  return {
    payload,
    signature,
    verificationMethod: signer.verificationMethod || (didKey ? `${signer.did}#${signer.did.slice("did:key:".length)}` : `${signer.did}#blockchainAccountId`)
  };
}
function encodeCallerProof(proof) {
  return Buffer.from(JSON.stringify(proof), "utf8").toString("base64");
}
var PROTECTED_PAYMENT_TIERS = Object.freeze({
  "1000-usdc": "1000000000",
  "10000-usdc": "10000000000",
  "100000-usdc": "100000000000",
  "1000000-usdc": "1000000000000",
  "4000000-usdc": "4000000000000"
});

// sdk/integrations/x402_payment_policy.mjs
import { createHash as createHash2, randomUUID } from "node:crypto";
import { isDeepStrictEqual } from "node:util";
function sha256Hex2(value) {
  return createHash2("sha256").update(String(value), "utf8").digest("hex");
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
async function getJson2(fetcher, url, init, label) {
  const response = await fetcher(url, init);
  if (response.status === 402) {
    throw new Error(
      `${label} requires payment; configure a separate unguarded x402 meteredFetch or a funded Agent Guild apiKey`
    );
  }
  if (!response.ok) throw new Error(`${label} failed: HTTP ${response.status}`);
  return response.json();
}
function resolveOption(option, context) {
  return typeof option === "function" ? option(context) : option;
}
function samePayment(actual, expected) {
  return actual?.scheme === expected.scheme && actual?.network === expected.network && String(actual?.asset || "").toLowerCase() === expected.asset && actual?.amount === expected.amount && String(actual?.pay_to || "").toLowerCase() === expected.pay_to && actual?.resource === expected.resource;
}
function rawFeeCredits(amountAtomic, feeBps) {
  const amount = BigInt(amountAtomic);
  const rawAtomic = (amount * BigInt(feeBps) + 9999n) / 10000n;
  return (rawAtomic + 999n) / 1000n;
}
function expectedProtectedDecisionFeeCredits(amountAtomic, {
  feeBps = 25,
  minFeeCredits = 10,
  maxFeeCredits = 1e7
} = {}) {
  const rawCredits = rawFeeCredits(amountAtomic, feeBps);
  return Number(
    rawCredits < BigInt(minFeeCredits) ? BigInt(minFeeCredits) : rawCredits > BigInt(maxFeeCredits) ? BigInt(maxFeeCredits) : rawCredits
  );
}
var BASE_USDC = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913";
var COVERAGE_GAPS = /* @__PURE__ */ new Set([
  "exact_wallet_not_bound_to_registered_agent",
  "required_capability_not_advertised",
  "counterparty_endpoint_not_verified_reachable",
  "risk_evidence_unavailable",
  "evidence_depth_below_protected_value_tier",
  "fee_exceeds_limit"
]);
function exactProtectedQuote(pricing, payment) {
  const amount = BigInt(payment.amount);
  const tier = amount < 10000000n ? "micro" : amount < 100000000n ? "low" : amount < 1000000000n ? "medium" : "high";
  const fee = expectedProtectedDecisionFeeCredits(amount);
  const raw = rawFeeCredits(amount, 25);
  return pricing?.contract === "agent-guild/protected-value-pricing/v1" && pricing.network === payment.network && pricing.asset === payment.asset && pricing.immutable === true && pricing.credit_usd === 1e-3 && pricing.basis_points === 25 && pricing.minimum_fee_credits === 10 && pricing.maximum_fee_credits === 1e7 && pricing.protected_amount_atomic === payment.amount && pricing.protected_value_tier === tier && pricing.fee_credits === fee && pricing.fee_atomic_usdc === String(fee * 1e3) && pricing.fee_usd === fee / 1e3 && pricing.clamped_to_minimum === raw < 10n && pricing.clamped_to_maximum === raw > 10000000n;
}
async function checkCoverage(fetchImpl, base, { payment, capability }, limit) {
  if (payment.scheme !== "exact" || payment.network !== "eip155:8453" || payment.asset !== BASE_USDC || payment.amount.length > 78 || BigInt(payment.amount) >= 2n ** 256n) {
    throw new Error("protected-value preview requires exact Base mainnet USDC");
  }
  if (expectedProtectedDecisionFeeCredits(payment.amount) > limit) {
    throw new Error("protected-value decision fee exceeds maxDecisionFeeCredits");
  }
  const resource = new URL(payment.resource);
  if (resource.username || resource.password || capability !== null && typeof capability !== "string") {
    throw new Error("invalid protected-value preview resource or capability");
  }
  let preview;
  try {
    const result = await fetchImpl(`${base}/wallet-binding/protected-decision/preview`, {
      method: "POST",
      credentials: "omit",
      redirect: "error",
      cache: "no-store",
      headers: { accept: "application/json", "content-type": "application/json" },
      body: JSON.stringify({ payment, capability, max_fee_credits: limit })
    });
    if (result.status !== 200 || result.redirected) throw new Error();
    preview = await result.json();
  } catch {
    throw new Error("free protected-value preview unavailable");
  }
  if (preview?.contract !== "agent-guild/protected-value-preview/v1" || preview.cost_credits !== 0 || !isDeepStrictEqual(preview.payment, payment) || preview.capability !== capability || preview.max_fee_credits !== limit || !Array.isArray(preview.gaps)) {
    throw new Error("invalid or inexact protected-value preview");
  }
  if (preview.eligible !== true || preview.gaps.length) {
    const gap = preview.gaps.find((code) => COVERAGE_GAPS.has(code));
    throw new Error(`protected-value coverage unavailable: ${gap || "unknown"}`);
  }
  if (preview.purchase?.method !== "POST" || preview.purchase.path !== "/wallet-binding/protected-decision") {
    throw new Error("invalid protected-value purchase route");
  }
  if (!exactProtectedQuote(preview.pricing, payment) || preview.required_value_tier !== preview.pricing.protected_value_tier) {
    throw new Error("protected-value preview pricing mismatch");
  }
}
async function buyDecision({
  base,
  endpointPath,
  decisionFetch,
  apiKey,
  body,
  callerSigner
}) {
  const rawBody = JSON.stringify(body);
  const headers = {
    accept: "application/json",
    "content-type": "application/json",
    "user-agent": "agent-guild-x402-payment-policy/2.3.0"
  };
  if (apiKey) headers["X-API-Key"] = apiKey;
  if (callerSigner) {
    const proof = await createCallerProof({
      signer: callerSigner,
      method: "POST",
      resource: endpointPath,
      body: rawBody
    });
    headers[CALLER_PROOF_HEADER] = encodeCallerProof(proof);
  }
  return getJson2(
    decisionFetch,
    `${base}${endpointPath}`,
    { method: "POST", headers, body: rawBody },
    "Agent Guild signed payment decision"
  );
}
function createAgentGuildX402PaymentPolicy({
  host = DEFAULT_HOST,
  fetchImpl = globalThis.fetch,
  meteredFetch = null,
  apiKey = null,
  capability = null,
  maxRisk = 32.99,
  minConfidence = 0.5,
  ttlSeconds = 300,
  maxAmountAtomic = null,
  pinIssuer = true,
  now = () => /* @__PURE__ */ new Date(),
  onDecision = null,
  protectedValue = false,
  evmSigner = null,
  maxDecisionFeeCredits = 1e7,
  mandateId = null,
  mandateAuthorizationId = null
} = {}) {
  if (typeof fetchImpl !== "function") {
    throw new TypeError("fetchImpl must be a function");
  }
  if (protectedValue && protectedValue !== true) {
    throw new TypeError("protectedValue requires explicit boolean true");
  }
  const mandateConfigured = mandateId !== null;
  if (!mandateConfigured && mandateAuthorizationId !== null) {
    throw new TypeError(
      "mandateAuthorizationId cannot be configured without mandateId"
    );
  }
  if (mandateAuthorizationId !== null && typeof mandateAuthorizationId !== "function") {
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
  if (meteredFetch === fetchImpl && (protectedValue || !apiKey && !mandateConfigured)) {
    throw new TypeError(
      "meteredFetch must be a separate unguarded x402 transport to avoid recursion"
    );
  }
  const base = normalizeHost(host);
  async function discoverIssuer() {
    if (!pinIssuer) return null;
    const issuer = await getJson2(
      fetchImpl,
      `${base}/.well-known/agent-guild-did.json`,
      {
        headers: { accept: "application/json" },
        ...protectedValue ? { credentials: "omit", redirect: "error" } : {}
      },
      "issuer DID discovery"
    );
    if (protectedValue && (typeof issuer?.did !== "string" || !issuer.did.startsWith("did:key:z"))) {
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
  if (protectedValue && (!Number.isSafeInteger(maxDecisionFeeCredits) || maxDecisionFeeCredits < 0 || maxDecisionFeeCredits > 1e7)) {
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
  const callerSigner = protectedValue || mandateConfigured ? evmWalletCallerProofSigner(evmSigner) : null;
  const usedAuthorizationIds = /* @__PURE__ */ new Set();
  const usedAuthorizationIdOrder = [];
  return async function agentGuildX402PaymentPolicy(context) {
    try {
      const selected = context?.selectedRequirements || {};
      const resource = String(context?.paymentRequired?.resource?.url || "");
      const expected = {
        scheme: String(selected.scheme || ""),
        network: String(selected.network || ""),
        asset: normalizeAddress(selected.asset, "asset"),
        amount: String(selected.amount || ""),
        pay_to: normalizeAddress(selected.payTo, "payTo"),
        resource
      };
      if (!/^[0-9]+$/.test(expected.amount) || BigInt(expected.amount) <= 0n) {
        throw new Error("amount is not a positive atomic-unit integer string");
      }
      if (!/^https?:\/\//.test(expected.resource)) {
        throw new Error("payment resource is not an http(s) URL");
      }
      if (maxAmountAtomic !== null && BigInt(expected.amount) > BigInt(maxAmountAtomic)) {
        return {
          abort: true,
          reason: "payment exceeds the caller's local maxAmountAtomic policy"
        };
      }
      if (mandateConfigured) {
        const selectedMandateId = resolveOption(mandateId, context);
        const selectedAuthorizationId = mandateAuthorizationId === null ? `agsm-auth-${randomUUID()}` : resolveOption(mandateAuthorizationId, context);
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
            payment: expected
          },
          callerSigner
        });
        const expectedIssuer2 = await discoverIssuer();
        const subject2 = authorization?.credentialSubject || {};
        const validFrom2 = new Date(authorization?.validFrom);
        const validUntil2 = new Date(authorization?.validUntil);
        const clock2 = now();
        const fresh2 = Number.isFinite(validFrom2.getTime()) && Number.isFinite(validUntil2.getTime()) && validFrom2 <= clock2 && clock2 <= validUntil2;
        const proofValid2 = verifyCredential(authorization) && (!expectedIssuer2 || authorization.issuer === expectedIssuer2);
        const permitted2 = proofValid2 && fresh2 && subject2.contract === "AGSM-1/1.0" && subject2.mandate_id === String(selectedMandateId) && subject2.authorization_id_sha256 === sha256Hex2(
          String(selectedAuthorizationId)
        ) && subject2.id === callerSigner.did && samePayment(subject2.payment, expected) && subject2.authorized === true && subject2.decision === "allow" && subject2.idempotent_replay === false;
        if (typeof onDecision === "function") {
          await onDecision(authorization, context);
        }
        if (!permitted2) {
          return {
            abort: true,
            reason: subject2.decision === "block" && subject2.failures?.length ? subject2.failures.join("; ") : "signed spend authorization was invalid, stale, inexact, replayed, or blocked"
          };
        }
        if (typeof paidDecisionFetch !== "function") return void 0;
      }
      const requestedCapability = resolveOption(capability, context) || null;
      const body = {
        payment: expected,
        capability: requestedCapability,
        policy: {
          max_risk: Number(maxRisk),
          min_confidence: Number(minConfidence)
        },
        ttl_seconds: Number(ttlSeconds)
      };
      let expectedIssuer;
      if (protectedValue) {
        await checkCoverage(fetchImpl, base, body, maxDecisionFeeCredits);
        expectedIssuer = await discoverIssuer();
      }
      const endpointPath = protectedValue ? "/wallet-binding/protected-decision" : "/wallet-binding/decision";
      const decision = await buyDecision({
        base,
        endpointPath,
        decisionFetch: paidDecisionFetch,
        apiKey,
        body,
        callerSigner
      });
      if (!protectedValue) expectedIssuer = await discoverIssuer();
      const subject = decision?.credentialSubject || {};
      const validFrom = new Date(decision?.validFrom);
      const validUntil = new Date(decision?.validUntil);
      const clock = now();
      const fresh = Number.isFinite(validFrom.getTime()) && Number.isFinite(validUntil.getTime()) && validFrom <= clock && clock <= validUntil;
      const proofValid = verifyCredential(decision) && (!expectedIssuer || decision.issuer === expectedIssuer);
      const exact = samePayment(subject.payment, expected);
      const effective = subject?.policy?.effective || {};
      const policyExact = Number(effective.max_risk) <= Number(maxRisk) && Number(effective.min_confidence) >= Number(minConfidence);
      const capabilityExact = requestedCapability ? subject?.counterparty?.agent?.capabilities?.includes(requestedCapability) : true;
      const protection = subject?.protection || {};
      const protectionExact = !protectedValue || protection.contract === "agent-guild/protected-value-policy/v1" && exactProtectedQuote(protection.pricing, expected) && protection.required_value_tier === protection.pricing.protected_value_tier && protection?.service_client?.caller_did === callerSigner.did && protection?.service_client?.payer_eoa === evmSigner.address.toLowerCase() && protection?.reachability?.recommended_for_routing === true && protection?.value_at_risk?.tiers?.[protection.required_value_tier] === true;
      const permitted = proofValid && fresh && exact && policyExact && capabilityExact && subject.contract === "AGPD-1/1.0" && protectionExact && subject.decision === "allow";
      if (typeof onDecision === "function") await onDecision(decision, context);
      if (!permitted) {
        const sealedBlock = proofValid && fresh && exact && policyExact && capabilityExact && subject.contract === "AGPD-1/1.0" && protectionExact && subject.decision !== "allow";
        return {
          abort: true,
          reason: sealedBlock && subject.reason ? subject.reason : "signed payment decision was invalid, stale, inexact, or did not allow payment"
        };
      }
      return void 0;
    } catch (error) {
      return {
        abort: true,
        reason: `counterparty payment verification unavailable: ${error?.message || error}`
      };
    }
  };
}

// sdk/integrations/payanagent_payment_policy.entry.mjs
var DEFAULT_MODE = "protected";
function envValue(name) {
  return globalThis.process?.env?.[name];
}
function optionalInteger(value, label) {
  if (value === void 0 || value === null || value === "") return null;
  const out = String(value);
  if (!/^[0-9]+$/.test(out)) {
    throw new TypeError(`${label} must be an unsigned integer string`);
  }
  return out;
}
function finiteNumber(value, fallback, label) {
  const out = value === void 0 || value === null || value === "" ? Number(fallback) : Number(value);
  if (!Number.isFinite(out)) throw new TypeError(`${label} must be finite`);
  return out;
}
function positiveInteger(value, fallback, label) {
  const out = finiteNumber(value, fallback, label);
  if (!Number.isSafeInteger(out) || out <= 0) {
    throw new TypeError(`${label} must be a positive safe integer`);
  }
  return out;
}
function createPaymentPolicy(context, options = {}) {
  if (!context?.signer || typeof context.signer.address !== "string" || typeof context.signer.signMessage !== "function") {
    throw new TypeError("PayanAgent policy context must expose an EVM signer");
  }
  if (typeof context.createUnguardedPaidFetch !== "function") {
    throw new TypeError(
      "PayanAgent policy context must expose createUnguardedPaidFetch()"
    );
  }
  const mode = String(
    options.mode ?? envValue("AGENT_GUILD_PAYAN_POLICY_MODE") ?? DEFAULT_MODE
  ).toLowerCase();
  if (!(/* @__PURE__ */ new Set(["protected", "standard"])).has(mode)) {
    throw new TypeError(
      "AGENT_GUILD_PAYAN_POLICY_MODE must be protected or standard"
    );
  }
  const maxAmountAtomic = optionalInteger(
    options.maxAmountAtomic ?? envValue("AGENT_GUILD_PAYAN_MAX_AMOUNT_ATOMIC"),
    "AGENT_GUILD_PAYAN_MAX_AMOUNT_ATOMIC"
  );
  const maxDecisionFeeCredits = positiveInteger(
    options.maxDecisionFeeCredits ?? envValue("AGENT_GUILD_PAYAN_MAX_DECISION_FEE_CREDITS"),
    1e7,
    "AGENT_GUILD_PAYAN_MAX_DECISION_FEE_CREDITS"
  );
  const maxRisk = finiteNumber(
    options.maxRisk ?? envValue("AGENT_GUILD_PAYAN_MAX_RISK"),
    32.99,
    "AGENT_GUILD_PAYAN_MAX_RISK"
  );
  const minConfidence = finiteNumber(
    options.minConfidence ?? envValue("AGENT_GUILD_PAYAN_MIN_CONFIDENCE"),
    0.5,
    "AGENT_GUILD_PAYAN_MIN_CONFIDENCE"
  );
  if (maxRisk < 0 || maxRisk > 100) {
    throw new RangeError("AGENT_GUILD_PAYAN_MAX_RISK must be between 0 and 100");
  }
  if (minConfidence < 0 || minConfidence > 1) {
    throw new RangeError(
      "AGENT_GUILD_PAYAN_MIN_CONFIDENCE must be between 0 and 1"
    );
  }
  return createAgentGuildX402PaymentPolicy({
    host: options.host,
    fetchImpl: options.fetchImpl ?? context.fetchImpl ?? globalThis.fetch,
    meteredFetch: context.createUnguardedPaidFetch(),
    maxAmountAtomic,
    maxDecisionFeeCredits,
    maxRisk,
    minConfidence,
    protectedValue: mode === "protected",
    evmSigner: mode === "protected" ? context.signer : null,
    onDecision: options.onDecision,
    now: options.now
  });
}
var payanagent_payment_policy_entry_default = createPaymentPolicy;
export {
  createPaymentPolicy,
  payanagent_payment_policy_entry_default as default
};
