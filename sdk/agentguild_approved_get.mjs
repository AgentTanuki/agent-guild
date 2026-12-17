// Optional, single-use guard for an x402 v2 GET. No transport, wallet or signer.
// The application supplies its own authenticated, revocable order record and
// separately pins the actual request. Never derive either from a 402 alone.
import { isDeepStrictEqual as equal } from "node:util";

const USDC = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913";
const stop = reason => ({ abort: true, reason });
const plain = v => v !== null && typeof v === "object"
  && Object.getPrototypeOf(v) === Object.prototype;
const shape = (v, fields) => plain(v)
  && Reflect.ownKeys(v).length === fields.length
  && fields.every(k => Object.hasOwn(v, k));
const id = s => typeof s === "string" && /^[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,127}$/.test(s);
const ms = t => Number.isSafeInteger(t) && t >= 1e12 && t < 1e13;

function checkRequest(r) {
  if (!shape(r, ["orderId", "merchantId", "method", "url"]) || r.method !== "GET"
      || !id(r.orderId) || !id(r.merchantId) || typeof r.url !== "string"
      || r.url.length > 4096 || r.url.includes("#") || /%(?![a-f0-9]{2})/i.test(r.url)) {
    return false;
  }
  const parsed = new URL(r.url);
  return parsed.protocol === "https:" && !parsed.username && !parsed.password
    && parsed.href === r.url;
}

function exactTerms(t) {
  return shape(t, ["scheme", "network", "asset", "amount", "payTo", "maxTimeoutSeconds", "extra"])
    && t.scheme === "exact" && t.network === "eip155:8453"
    && typeof t.asset === "string" && t.asset.toLowerCase() === USDC
    && typeof t.payTo === "string" && /^0x(?!0{40}$)[a-fA-F0-9]{40}$/.test(t.payTo)
    && typeof t.amount === "string" && /^[1-9][0-9]{0,77}$/.test(t.amount)
    && BigInt(t.amount) < 2n ** 256n
    && Number.isSafeInteger(t.maxTimeoutSeconds) && t.maxTimeoutSeconds > 0
    && plain(t.extra);
}

function concreteGet(input, url, bazaar) {
  // This narrow profile accepts concrete, string-valued query parameters.
  // Missing, repeated or example-only inputs require another free request.
  if (input?.type !== "http" || input.method !== "GET") return false;
  const fields = ["type", "method"];
  if (Object.hasOwn(input, "queryParams")) fields.push("queryParams");
  if (!shape(input, fields)) return false;
  const values = fields.length === 3 ? input.queryParams : {};
  if (!plain(values)) return false;
  const params = new URL(url).searchParams;
  if (params.size !== new Set(params.keys()).size || !equal(Object.fromEntries(params), values)) {
    return false;
  }
  const schema = bazaar.schema?.properties?.input?.properties?.queryParams;
  const required = schema?.required === undefined ? [] : schema.required;
  return Array.isArray(required) && required.every(k => typeof k === "string"
    && params.has(k) && params.get(k).trim().length > 0);
}

function executable(q) {
  return plain(q) && (!Object.hasOwn(q, "discovery_only") || q.discovery_only === false)
    && (!Object.hasOwn(q, "executable") || q.executable === true);
}

function quoteFits(ctx, request) {
  const q = ctx?.paymentRequired;
  const t = ctx?.selectedRequirements;
  const e = q?.extensions;
  const input = e?.bazaar?.info?.input;
  return q?.x402Version === 2 && q.resource?.url === request.url
    && exactTerms(t) && Array.isArray(q.accepts)
    && q.accepts.filter(x => equal(x, t)).length === 1
    && plain(e) && !Object.hasOwn(e, "agent-guild-discovery")
    && !/^\s*discovery_only:/i.test(String(q.error || ""))
    && executable(q) && (!Object.hasOwn(q, "detail") || executable(q.detail))
    && concreteGet(input, request.url, e.bazaar);
}

function covered(a, request, selected, clock) {
  return shape(a, ["state", "revision", "request", "requirements", "expiresAtMs"])
    && a.state === "approved" && id(a.revision) && equal(a.request, request)
    && equal(a.requirements, selected)
    && ms(clock) && ms(a.expiresAtMs) && clock < a.expiresAtMs;
}

/**
 * Make a fresh hook for one pinned request on one isolated client. readApproval
 * is a trusted application lookup, never a seller-supplied URL. The downstream
 * policy may charge a separate fee. It must return undefined on success.
 * The hook cannot observe the transport. For more than one hook or process,
 * provide the same durable reserveReview(orderId) function to every worker.
 */
export function createApprovedGetHook({
  request, readApproval, policy, now = Date.now, reserveReview = null,
} = {}) {
  if (typeof readApproval !== "function" || typeof policy !== "function" || typeof now !== "function") {
    throw new TypeError("A local approval reader, policy and clock are required");
  }
  if (reserveReview !== null && typeof reserveReview !== "function") {
    throw new TypeError("A reservation must be a function");
  }
  const pinned = structuredClone(request);
  if (!checkRequest(pinned) || !equal(request, pinned)) {
    throw new TypeError("A pinned, bodyless HTTPS GET and order identifiers are required");
  }
  let used = false;
  return async function beforeCreation(ctx) {
    // Consume before any await. Ambiguous failures need reconciliation.
    if (used) return stop("Order hook already used");
    used = true;
    try {
      if (!equal(request, pinned) || !quoteFits(ctx, pinned)) return stop("Quote or request mismatch");
      const quote = structuredClone(ctx);
      const unchanged = () => equal(request, pinned) && equal(ctx, quote);
      const first = structuredClone(await readApproval(pinned.orderId));
      let start = now();
      if (!unchanged() || !covered(first, pinned, quote.selectedRequirements, start)) {
        return stop("Current order approval missing or different");
      }
      if (reserveReview) {
        if (await reserveReview(pinned.orderId) !== true) return stop("Review slot unavailable");
        // Acquiring the shared slot can take time. Recheck before a paid step.
        const latest = await readApproval(pinned.orderId);
        const ready = now();
        if (!unchanged() || !equal(first, latest) || ready < start
            || !covered(latest, pinned, quote.selectedRequirements, ready)) {
          return stop("Order changed while reserving the review");
        }
        start = ready;
      }
      // No local order reference, approval record or clock is sent to policy.
      const copy = structuredClone(quote);
      const decision = await policy(copy);
      if (decision !== undefined || !unchanged() || !equal(copy, quote)) {
        return stop("Policy refused or context changed");
      }
      const current = await readApproval(pinned.orderId);
      const end = now();
      if (!unchanged() || !equal(first, current) || !covered(current, pinned, quote.selectedRequirements, end)
          || end < start) {
        return stop("Order changed or expired during review");
      }
      return undefined;
    } catch {
      return stop("Order check unavailable");
    }
  };
}
