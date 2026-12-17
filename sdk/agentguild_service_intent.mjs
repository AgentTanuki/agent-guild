// Offline comparison for a single service sold for native USDC on Base.
// JSON records come from separate, caller-authenticated channels. No signing,
// payment, state change or network call. A match cannot authorise work.
import { createHash } from "node:crypto";
import { canon, publicKeyFromDid, verifyMachineEnvelope } from "./agentguild_verify.mjs";

export const ASSET = "eip155:8453/erc20:0x833589fcd6edb6e08f4c7c32d4f71b54bda02913";
const PURPOSE = "agent-guild/service-intent/v1";
const HEX = /^[0-9a-f]{64}$/;
const SHARED = ["order_id", "terms_sha256", "unit", "fee_atomic", "asset", "pay_to",
  "from_s", "before_s"];
const FIELDS = ["action", "actor", "counterparty", ...SHARED];
const STATE = ["offer_sha256", "state", "observed_s", "buyer_policy", "challenge"];
const TOKEN = /^[0-9a-f]{32}$/;
const sha = x => createHash("sha256").update(canon(x), "utf8").digest("hex");
const matches = (pattern, x) => typeof x === "string" && pattern.test(x);
const clock = n => Number.isSafeInteger(n) && n >= 1 && n <= 253402300799;
const exact = (x, fields) => x !== null && typeof x === "object" &&
  Object.getPrototypeOf(x) === Object.prototype &&
  Reflect.ownKeys(x).length === fields.length &&
  fields.every(k => Object.hasOwn(x, k) && "value" in Object.getOwnPropertyDescriptor(x, k) &&
    Object.prototype.propertyIsEnumerable.call(x, k));

function didKey(id) {
  if (!matches(/^did:key:z[1-9A-HJ-NP-Za-km-z]{47}$/, id)) return false;
  try { return publicKeyFromDid(id).length === 32; } catch { return false; }
}

function address(x) {
  return matches(/^0x[0-9a-f]{40}$/, x) && !/^0x0+$/.test(x);
}

function party(id) {
  const prefix = "did:pkh:eip155:8453:";
  return didKey(id) || (typeof id === "string" && id.startsWith(prefix) &&
    address(id.slice(prefix.length)));
}

function valid(x) {
  return exact(x, FIELDS) && party(x.actor) && party(x.counterparty) &&
    x.actor !== x.counterparty && ["sell", "buy"].includes(x.action) &&
    matches(TOKEN, x.order_id) && matches(HEX, x.terms_sha256) &&
    ["job", "review", "batch"].includes(x.unit) &&
    matches(/^[1-9][0-9]{0,17}$/, x.fee_atomic) && x.asset === ASSET &&
    address(x.pay_to) && clock(x.from_s) && clock(x.before_s) && x.from_s < x.before_s;
}

// A revision changes the digest. Store the first authenticated offer separately.
export function offerDigest(offer) {
  if (!valid(offer) || offer.action !== "sell") throw new TypeError("invalid offer");
  return sha({ purpose: PURPOSE, offer });
}

function result(status, reason) {
  return { status, reason, authorized_actions: [], funds_verified: false,
    payment_verified: false, requests_sent: 0 };
}
const hold = reason => result("hold", reason);

function compare(offer, readback, status, now) {
  if (!valid(offer) || !valid(readback)) return "invalid_terms";
  if (offer.action !== "sell" || readback.action !== "buy" ||
      offer.actor !== readback.counterparty || offer.counterparty !== readback.actor)
    return "who_pays";
  for (const field of SHARED) {
    if (offer[field] !== readback[field]) return "different_" + field;
  }
  const payee = "did:pkh:eip155:8453:" + offer.pay_to;
  if (readback.actor === payee || (!didKey(offer.actor) && offer.actor !== payee))
    return "payee_conflict";
  if (!exact(status, STATE) || status.offer_sha256 !== offerDigest(offer)) return "different_offer";
  if (!clock(now) || !clock(status.observed_s) || status.observed_s > now ||
      now - status.observed_s >= 60) return "refresh_status";
  if (now < offer.from_s || status.observed_s < offer.from_s || now >= offer.before_s)
    return "outside_window";
  if (status.state !== "open") return "order_not_open";
  if (status.buyer_policy !== "confirmed") return "buyer_policy_unknown";
  if (!matches(TOKEN, status.challenge)) return "missing_challenge";
  return null;
}

export function compareIntent(offer, readback, status, now) {
  const reason = compare(offer, readback, status, now);
  return reason ? hold(reason) : result("terms_match", null);
}

// For parties who both want a portable record. Returns inert input for the
// existing SDK. A separate client would need its own explicit fee authority.
function options(offer, readback, challenge) {
  return { kind: "intent", recipient: offer.actor, nonce: challenge, ttlSeconds: 300,
    payloadSha256: sha({ purpose: PURPOSE, challenge, offer, readback }) };
}

export function prepareIntent(offer, readback, status, now) {
  const reason = compare(offer, readback, status, now);
  if (reason) return hold(reason);
  if (offer.before_s - now < 60) return hold("too_little_time");
  return { ...result("unsigned_preview", null),
    input: options(offer, readback, status.challenge) };
}

function micros(iso) {
  // AG emits UTC with optional six-digit microseconds. Preserve the interval
  // at the boundary instead of rounding a future issuance down to a second.
  if (!matches(/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{6})?\+00:00$/, iso)) throw Error();
  const sec = iso.slice(0, 19);
  const d = new Date(sec + "Z");
  if (d.toISOString().slice(0, 19) !== sec) throw Error();
  return BigInt(d.getTime()) * 1000n + BigInt(iso[19] === "." ? iso.slice(20, 26) : 0);
}

// The trusted issuer comes from configuration, never from the enclosed proof.
// A new call must check the order again. The envelope cannot preserve open status.
export function checkIntent(offer, readback, status, now, expectedIssuer, envelope) {
  const reason = compare(offer, readback, status, now);
  if (reason) return hold(reason);
  if (!didKey(expectedIssuer)) return hold("missing_issuer_pin");
  try {
    const proof = verifyMachineEnvelope(envelope, { expectedIssuer, now: new Date(now * 1000) });
    if (!proof.valid || !proof.issuerMatches || envelope.version !== 1) return hold("invalid_record");
    const intent = options(offer, readback, status.challenge);
    const sender = readback.actor;
    const auth = didKey(sender) ? "agent-guild/caller-proof/v1" : "agent-guild/caller-proof-evm/v1";
    if (proof.senderDid !== sender || envelope.sender.authentication !== auth ||
        envelope.sender.caller_proof_verified !== true) return hold("wrong_sender");
    const message = { kind: intent.kind, recipient: intent.recipient, nonce: intent.nonce,
      payload_sha256: intent.payloadSha256 };
    if (canon(envelope.message) !== canon(message) ||
        envelope.id !== "urn:sha256:" + sha({ protocol: envelope.protocol, sender, message }))
      return hold("wrong_message");
    const start = micros(envelope.issued_at), end = micros(envelope.valid_until);
    const t = BigInt(now) * 1000000n;
    if (start > t || t >= end || start < BigInt(offer.from_s) * 1000000n ||
        end - start !== BigInt(intent.ttlSeconds) * 1000000n) return hold("record_window");
    return result("buyer_intent_authenticated", null);
  } catch {
    return hold("invalid_record");
  }
}
