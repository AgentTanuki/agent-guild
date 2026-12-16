// Offline comparison only. No signer, wallet, network, refund or payment API.
// The allocation, expected GET and authorisation deadline come from a trusted
// local order. An EIP-3009 message alone does not contain a URL or sample ID.
import { createHash } from "node:crypto";
import { isDeepStrictEqual } from "node:util";

const USDC = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913";
const TYPE = "TransferWithAuthorization";
const LAYOUT = [
  ["from", "address"], ["to", "address"], ["value", "uint256"],
  ["validAfter", "uint256"], ["validBefore", "uint256"], ["nonce", "bytes32"],
].map(([name, type]) => ({ name, type }));
const digest = fields => createHash("sha256").update(JSON.stringify(fields)).digest("hex");
const denied = { authorizes_payment: false, authorizes_retry: false };
const hold = reason => Object.freeze({ state: "hold", reason, ...denied });
const pin = x => typeof x === "string" && /^[a-f0-9]{64}$/.test(x);
const time = x => Number.isSafeInteger(x) && x > 0;
const address = x => typeof x === "string" && /^0x[0-9a-fA-F]{40}$/.test(x)
  && !/^0x0{40}$/.test(x) ? x.toLowerCase() : null;

function exact(obj, keys) {
  return obj !== null && typeof obj === "object" && Object.getPrototypeOf(obj) === Object.prototype
    && Reflect.ownKeys(obj).length === keys.length
    && keys.every(k => Object.hasOwn(Object.getOwnPropertyDescriptor(obj, k) ?? {}, "value"));
}

function layout(types) {
  if (!exact(types, [TYPE])) return false;
  const fields = types[TYPE];
  if (!Array.isArray(fields) || fields.length !== LAYOUT.length) return false;
  for (let i = 0; i < LAYOUT.length; i++) {
    const descriptor = Object.getOwnPropertyDescriptor(fields, i);
    if (!descriptor || !exact(descriptor.value, ["name", "type"])) return false;
  }
  return isDeepStrictEqual(fields, LAYOUT);
}

function target(x) {
  if (typeof x !== "string" || x.length > 2048 || !/^https:\/\/[^/?#]/.test(x)
      || /^https:\/\/[^/?]*@/.test(x) || /[\x00-\x20\x7f\\#]/.test(x)) return false;
  const url = new URL(x);
  return url.hostname && !url.username && !url.password && url.href === x;
}

/**
 * Create one local reader per approved sample. Accept the v2 exact Base USDC
 * EIP-3009 shape used by the x402 EVM client. Input is inert data only.
 * expiresAt and now are UTC seconds. Store records privately and atomically
 * in the existing order journal. A review never authorises a signature.
 */
export function createBaseUsdcTransferReview(options) {
  if (!exact(options, ["allocation", "expiresAt", "payer", "expectedPayment"])) {
    throw new TypeError("expected an allocation digest, deadline, payer and order");
  }
  const { allocation, expiresAt, expectedPayment: q } = options;
  const payer = address(options.payer);
  if (!payer || !pin(allocation) || !time(expiresAt)
      || !exact(q, ["scheme", "network", "asset", "payTo", "amount", "resource", "maxTimeoutSeconds"])
      || q.scheme !== "exact" || q.network !== "eip155:8453" || address(q.asset) !== USDC
      || !address(q.payTo) || !target(q.resource) || !time(q.maxTimeoutSeconds)
      || typeof q.amount !== "string" || !/^[1-9][0-9]{0,77}$/.test(q.amount)
      || BigInt(q.amount) >= 2n ** 256n) {
    throw new TypeError("unsupported order");
  }
  const { resource, amount, maxTimeoutSeconds } = q;
  const payee = address(q.payTo);
  const order = digest(["ag-order-v1", allocation, "GET", resource, "exact", q.network,
    USDC, payer, payee, amount, maxTimeoutSeconds, expiresAt]);
  return function review(input) {
    if (!exact(input, ["now", "request", "typedData"]) || !time(input.now)) return hold("input");
    const { now, request, typedData: t } = input;
    if (!exact(request, ["allocation", "method", "url", "status", "redirected"])
        || request.allocation !== allocation || request.url !== resource || request.method !== "GET"
        || request.status !== 402 || request.redirected !== false) return hold("request");
    if (!exact(t, ["domain", "types", "primaryType", "message"])
        || t.primaryType !== TYPE || !layout(t.types)) return hold("layout");
    const d = t.domain;
    if (!exact(d, ["name", "version", "chainId", "verifyingContract"])
        || d.name !== "USD Coin" || d.version !== "2" || d.chainId !== 8453
        || address(d.verifyingContract) !== USDC) return hold("domain");
    const m = t.message;
    if (!exact(m, LAYOUT.map(v => v.name))
        || address(m.from) !== payer || address(m.to) !== payee
        || m.value !== BigInt(amount)) return hold("transfer");
    if (typeof m.nonce !== "string" || !/^0x[0-9a-fA-F]{64}$/.test(m.nonce)) return hold("nonce");
    if (m.validAfter !== 0n || typeof m.validBefore !== "bigint"
        || m.validBefore <= BigInt(now) || m.validBefore > BigInt(expiresAt)
        || m.validBefore > BigInt(now) + BigInt(maxTimeoutSeconds)) return hold("time");
    // The same nonce has a single scope for the token, chain and payer,
    // even if two workers attach different recipients or job labels.
    const authorization = digest(["ag-eip3009-id-v1", 8453, USDC, payer, m.nonce.toLowerCase()]);
    const transfer = digest(["ag-eip3009-value-v1", authorization, payee, amount, "0", String(m.validBefore)]);
    return Object.freeze({ state: "fields_match", allocation, order, authorization, transfer, ...denied });
  };
}

/** Only compare trusted local records. Digests are not a proof of origin. */
export function compareTransferReviews(rows) {
  if (!Array.isArray(rows) || rows.length < 1 || rows.length > 256) return hold("count");
  const allocationTerms = new Map(), orderKeys = new Map(), keyUses = new Map(), keyValues = new Map();
  const conflicts = new Set(), seen = new Set();
  function bind(table, id, value, reason) {
    if (table.has(id) && table.get(id) !== value) conflicts.add(reason);
    else table.set(id, value);
  }
  for (const row of rows) {
    if (!exact(row, ["state", "allocation", "order", "authorization", "transfer", ...Object.keys(denied)])
        || row.state !== "fields_match" || row.authorizes_payment !== false || row.authorizes_retry !== false
        || ![row.allocation, row.order, row.authorization, row.transfer].every(pin)) return hold("evidence");
    const { allocation, order, authorization, transfer } = row;
    bind(allocationTerms, allocation, order, "allocation_changed");
    bind(orderKeys, order, authorization, "multiple_authorizations");
    bind(keyUses, authorization, order, "authorization_reused");
    bind(keyValues, authorization, transfer, "transfer_changed");
    seen.add([allocation, order, authorization, transfer].join("."));
  }
  return Object.freeze({ state: conflicts.size ? "hold" : "observed", rows: rows.length,
    repeats: rows.length - seen.size, conflicts: Object.freeze([...conflicts].sort()), ...denied });
}
