import test from "node:test";
import assert from "node:assert/strict";
import { createHash, randomBytes } from "node:crypto";
import { canon, verifyMachineEnvelope } from "../../sdk/agentguild_verify.mjs";
import { didKeySigner, machineEnvelopeRequest } from "../../sdk/agentguild_envelope_client.mjs";
import { compareIntent, offerDigest, prepareIntent, checkIntent } from "../../sdk/agentguild_service_intent.mjs";
import { example, sample } from "./example.mjs";

const { offer, readback, status, now } = example();
const stamp = didKeySigner(randomBytes(32));
const hash = obj => createHash("sha256").update(canon(obj)).digest("hex");
const original = sample().optional_record.input;
const caller = { did: readback.actor, authentication: "agent-guild/caller-proof-evm/v1",
  caller_proof_verified: true };
const iso = n => new Date(n * 1000).toISOString().replace(".000Z", "+00:00");

// Isolated issuer double. No account, production keys, wallet, fetch or purchase.
async function record({ input = original, sender = caller, change = {}, extra = {} } = {}) {
  const { ttl_seconds, ...data } = machineEnvelopeRequest(input);
  const message = { ...data, ...extra };
  const protocol = "agent-guild/machine-envelope/v1";
  const body = { type: "AgentGuildMachineEnvelope", version: 1, protocol,
    id: "urn:sha256:" + hash({ protocol, sender: sender.did, message }),
    issuer: stamp.did, issued_at: iso(now - 1), valid_until: iso(now - 1 + ttl_seconds),
    sender, message, ...change };
  const proof = (await stamp.sign(Buffer.from(canon(body)))).toString("hex");
  return { ...body, proof, envelope_sha256: hash({ ...body, proof }) };
}

function check(envelope, opts = {}) {
  return checkIntent(offer, readback, opts.status ?? status, opts.now ?? now,
    opts.pin ?? stamp.did, envelope);
}
function inert(out) {
  assert.deepEqual(out.authorized_actions, []);
  assert.equal(out.payment_verified, false);
  assert.equal(out.funds_verified, false);
  assert.equal(out.requests_sent, 0);
}
function held(out, reason) {
  inert(out);
  assert.equal(out.status, "hold");
  assert.equal(Object.hasOwn(out, "input"), false);
  if (reason) assert.equal(out.reason, reason);
}

test("same terms give an unsigned preview, with no payment or work", () => {
  const x = sample();
  assert.equal(x.same_order.status, "terms_match");
  assert.equal(x.optional_record.status, "unsigned_preview");
  Object.values(x).forEach(inert);
  assert.equal(original.payloadSha256, "4f296cb06ccfad8802e4ed66e0ebd3ef664d5d6930cb695cfe2bf43394dcb097");
  assert.deepEqual(Object.keys(machineEnvelopeRequest(original)).sort(),
    ["kind", "nonce", "payload_sha256", "recipient", "ttl_seconds"]);
});

test("two sellers, two buyers or a substituted actor", () => {
  for (const [a, b] of [[offer, { ...readback, action: "sell" }],
    [{ ...offer, action: "buy" }, readback], [offer, { ...readback, actor: stamp.did }]]) {
    held(prepareIntent(a, b, status, now), "who_pays");
  }
});
for (const [field, value] of Object.entries({
  fee_atomic: "10000000", unit: "batch", terms_sha256: "2".repeat(64),
  pay_to: "0x" + "c".repeat(40), before_s: now + 10, from_s: now - 2, order_id: "3".repeat(32),
})) {
  test("different " + field, () => held(prepareIntent(offer,
    { ...readback, [field]: value }, status, now), "different_" + field));
}
test("invalid shapes, precision and confusing assets", () => {
  for (const x of [{ ...readback, asset: "USDC" }, { ...readback, fee_atomic: 3 },
    { ...readback, fee_atomic: "03000000" }, { ...readback, fee_atomic: "3.00" },
    { ...readback, note: "changed" }, { ...readback, actor: "did:key:zXX" },
    { ...readback, actor: readback.counterparty }, { ...readback, pay_to: "0x" + "0".repeat(40) },
    { ...readback, order_id: readback.order_id + "\n" }, null, {}, []]) {
    held(compareIntent(offer, x, status, now), "invalid_terms");
  }
});
test("matching changes cannot replace pinned offer", () => {
  const edit = { fee_atomic: "9900000" };
  held(compareIntent({ ...offer, ...edit }, { ...readback, ...edit }, status, now), "different_offer");
});
test("both records direct funds to buyer or third account", () => {
  for (const x of ["b", "d"]) {
    const pay_to = "0x" + x.repeat(40);
    const a = { ...offer, pay_to };
    held(compareIntent(a, { ...readback, pay_to }, { ...status, offer_sha256: offerDigest(a) }, now),
      "payee_conflict");
  }
});
test("missing policy, closure, changed mandate, stale or future status", () => {
  for (const edit of [{ state: "closed" }, { state: "withdrawn" }, { state: "unknown" },
    { buyer_policy: "pending" }, { buyer_policy: "receive_only" }, { observed_s: now - 60 },
    { observed_s: now + 1 }, { challenge: "" }, { observed_s: now - 20 }, { extra: 1 }]) {
    held(prepareIntent(offer, readback, { ...status, ...edit }, now));
  }
  for (const t of [NaN, Infinity, "1800000010", now + 0.1]) held(compareIntent(offer, readback, status, t));
});
test("one-minute freshness and half-open validity window", () => {
  for (const [t, ok] of [[offer.from_s, true], [offer.before_s - 1, true], [offer.before_s, false]]) {
    const s = { ...status, observed_s: t };
    assert.equal(compareIntent(offer, readback, s, t).status === "terms_match", ok);
    if (t === offer.before_s - 1) held(prepareIntent(offer, readback, s, t), "too_little_time");
  }
  assert.equal(compareIntent(offer, readback, status, status.observed_s + 59).status, "terms_match");
  held(compareIntent(offer, readback, status, status.observed_s + 60), "refresh_status");
});
test("legitimate record on current offer is still evidence only", async () => {
  const r = check(await record());
  assert.equal(r.status, "buyer_intent_authenticated");
  inert(r);
});
test("DID key caller on a distinct order", async () => {
  const other = didKeySigner(randomBytes(32)).did;
  const a = { ...offer, counterparty: other };
  const b = { ...readback, actor: other };
  const s = { ...status, offer_sha256: offerDigest(a) };
  const sender = { ...caller, authentication: "agent-guild/caller-proof/v1", did: other };
  const e = await record({ input: prepareIntent(a, b, s, now).input, sender });
  assert.equal(checkIntent(a, b, s, now, stamp.did, e).status, "buyer_intent_authenticated");
});
test("signed but wrong intent, kind, recipient, nonce, time or participant", async () => {
  for (const opts of [{ input: { ...original, payloadSha256: "9".repeat(64) } },
    { input: { ...original, kind: "offer" } }, { input: { ...original, recipient: stamp.did } },
    { input: { ...original, nonce: "f".repeat(32) } }, { input: { ...original, ttlSeconds: 301 } },
    { extra: { resource: "other" } }, { change: { id: "wrong" } },
    { sender: { ...caller, did: offer.actor } }, { sender: { ...caller, caller_proof_verified: false } },
    { sender: { ...caller, authentication: "agent-guild/caller-proof/v1" } },
    { change: { issued_at: iso(now + 1), valid_until: iso(now + 301) } }]) {
    const e = await record(opts);
    assert.ok(verifyMachineEnvelope(e, { expectedIssuer: stamp.did, now: new Date(now * 1000) }).valid);
    held(check(e));
  }
});
test("fresh issuer signature cannot reopen an order or serve the next challenge", async () => {
  const e = await record();
  held(check(e, { status: { ...status, state: "withdrawn" } }), "order_not_open");
  held(check(e, { status: { ...status, challenge: "b".repeat(32) } }), "wrong_message");
  held(check(e, { pin: "" }), "missing_issuer_pin");
  held(check(e, { pin: didKeySigner(randomBytes(32)).did }));
  held(check({ ...e, proof: "11".repeat(64) }));
});
test("reject exact end, malformed time, old and fractional future issuance", async () => {
  const end = now + 299;
  held(check(await record(), { now: end, status: { ...status, observed_s: end } }));
  const change = { issued_at: iso(now).replace("+00:00", ".000001+00:00"),
    valid_until: iso(now + 300).replace("+00:00", ".000001+00:00") };
  held(check(await record({ change })), "record_window");
  held(check(await record({ change: { issued_at: iso(now - 20), valid_until: iso(now + 280) } })));
  held(check(await record({ change: { issued_at: "yesterday" } })));
});
