// Run with node --test verifiers/review-window/test_window.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { randomBytes, createHash } from "node:crypto";
import { canon } from "../../sdk/agentguild_verify.mjs";
import {
  didKeySigner, machineEnvelopeRequest, CALLER_PROOF_PROTOCOL, MACHINE_ENVELOPE_PROTOCOL,
} from "../../sdk/agentguild_envelope_client.mjs";
import {
  VERSION, BATCH_LIMIT, TTL_SECONDS, acceptanceBytes, parseCanonical, prepareBatch,
  localObservationBytes, review,
} from "../../sdk/agentguild_review_window.mjs";

const agent = () => didKeySigner(randomBytes(32));
const lead = agent(), worker = agent(), stamp = agent(), other = agent();
const nonce = () => randomBytes(16).toString("hex");
const token = () => randomBytes(32).toString("hex");
const bytes = (x) => Buffer.from(canon(x));
const hash = x => createHash("sha256").update(bytes(x)).digest("hex");
const sign = async (who, data) => (await who.sign(data)).toString("hex");
const limit = 1800000000123456;
const ttl = TTL_SECONDS * 1e6;
const offer = (extra = {}) => ({
  worker: worker.did, coordinator: lead.did, clock: "coordinator",
  opens_us: limit - 60e6, cutoff_us: limit, include_cutoff: false,
  turn: nonce(), work_sha256: token(), ...extra,
});
const accept = async (o, who = worker) => ({ offer: o, signature: await sign(who, acceptanceBytes(o)) });
function held(r, reason) {
  assert.equal(r.version, VERSION);
  assert.equal(r.decision, "hold");
  assert.deepEqual(r.authorized_actions, []);
  assert.equal(r.requests_sent, 0);
  assert.equal(r.new_reads, 0);
  for (const k of ["proves_completion", "proves_payment", "may_blame_worker"]) assert.equal(r[k], false);
  assert.equal(r.reason, reason);
  return r;
}
const seen = (r, b, p, now = limit + 10) => review(r.offer, r.signature, b, p, now);
const local = async (b, t, who = lead) => ({
  observed_us: t, signature: await sign(who, localObservationBytes(b, t)),
});
function iso(t) {
  return new Date(Math.floor(t / 1000)).toISOString().slice(0, 19) + "." +
    (t % 1e6).toString().padStart(6, "0") + "+00:00";
}
// A stand-in key and minimal signed metadata. No live service, money or clock.
async function issued(preview, t, change = {}, signer = stamp) {
  const { ttl_seconds, ...message } = preview.request;
  const protocol = MACHINE_ENVELOPE_PROTOCOL;
  const body = {
    type: "AgentGuildMachineEnvelope", version: 1, protocol, issuer: signer.did,
    issued_at: iso(t), valid_until: iso(t + ttl_seconds * 1e6), message,
    sender: { did: lead.did, authentication: CALLER_PROOF_PROTOCOL, caller_proof_verified: true },
    attestation_scope: { synthetic: true }, verification: { suite: "eddsa-jcs-2022" }, ...change,
  };
  body.id ??= "urn:sha256:" + hash({ protocol, sender: body.sender.did, message: body.message });
  body.proof = await sign(signer, bytes(body));
  return { ...body, envelope_sha256: hash(body) };
}

test("a name is insufficient and a signature has no clock", async () => {
  const a = await accept(offer());
  held(review(a.offer, null, null, null, limit), "assignment_only");
  held(seen(a), "signature_only");
  held(seen({ ...a, signature: "" }), "unresolved");
  held(seen(a, null, {}), "unresolved");
  assert.equal(acceptanceBytes(a.offer).toString(), canon({
    act: "accept_local_review_only", offer: a.offer, protocol: VERSION,
  }));
});

for (const clock of ["coordinator", stamp.did]) {
  const name = clock === "coordinator" ? "coordinator" : "issuer";
  test(name + " clock keeps the last microsecond and each worker's cutoff", async () => {
    const a = await accept(offer({ clock }));
    const b = await accept(offer({ clock, include_cutoff: true, worker: other.did }), other);
    const preview = prepareBatch([b, a], nonce(), limit - 1);
    held(preview, name === "issuer" ? "issuer_preview" : "local_preview");
    const { batch } = preview;
    const start = a.offer.opens_us;
    for (const t of [start - 1, start, limit - 1, limit, limit + 1]) {
      const proof = name === "issuer" ? await issued(preview, t) : await local(batch, t);
      for (const r of [a, b]) {
        const ok = t >= start && (t < limit || (t === limit && r === b));
        const result = held(seen(r, batch, proof), ok ? "acceptance_observed" : "outside_window");
        assert.equal(result.clock, name);
        assert.equal(result.window, ok ? "within" : t < start ? "early" : "outside");
        assert.equal(result.observed_us, t);
        assert.equal(result.observed_entries, 2);
        held(seen(r, batch, proof, t - 1), "unresolved");
        held(seen(r, batch, proof, t + ttl), "unresolved");
        held(seen(r, batch, proof, t + ttl - 1), result.reason);
      }
    }
  });
}

test("a local witness cannot stand in for an issuer or another coordinator", async () => {
  const r = await accept(offer());
  const p = prepareBatch([r], nonce(), limit - 4);
  assert.equal(p.request, undefined);
  const proof = await local(p.batch, limit - 1);
  held(seen(r, p.batch, { ...proof, observed_us: limit - 2 }), "unresolved");
  held(seen(r, p.batch, { ...proof, ok: true }), "unresolved");
  held(seen(r, p.batch, await local(p.batch, limit - 1, other)), "unresolved");
  const a = await accept(offer({ clock: stamp.did }));
  const u = prepareBatch([a], nonce(), limit - 4);
  held(seen(a, u.batch, proof), "unresolved");
  held(seen(r, p.batch, await issued(u, limit)), "unresolved");
  assert.throws(() => localObservationBytes(u.batch, limit));
});

test("the signed scope, assignments, timing rule and worker bind independently", async () => {
  const a = await accept(offer());
  const { batch } = prepareBatch([a], nonce(), limit - 2);
  const proof = await local(batch, limit - 1);
  for (const patch of [{ worker: other.did }, { coordinator: other.did }, { clock: stamp.did },
    { opens_us: limit - 1 }, { cutoff_us: limit + 1 }, { include_cutoff: true },
    { turn: nonce() }, { work_sha256: token() }]) {
    const changed = { ...a.offer, ...patch };
    held(seen({ ...a, offer: changed }, batch, proof), "unresolved");
    // Even a fresh, valid signature for a different offer is absent from this batch.
    held(seen(await accept(changed, patch.worker ? other : worker), batch, proof), "unresolved");
  }
  const wrong = await accept(a.offer, other);
  held(seen(wrong, batch, proof), "unresolved");
  held(prepareBatch([wrong], nonce(), limit - 1), "no_batch");
});

test("reject mixed or conflicting rows, duplicate turns, missing inputs and closed windows", async () => {
  const a = await accept(offer());
  for (const rows of [null, [], [null], [a, a], [{ ...a, extra: 0 }], [a, null],
    [a, await accept(offer({ coordinator: other.did }))],
    [a, await accept(offer({ clock: stamp.did }))],
    [a, await accept(offer({ turn: a.offer.turn }))]]) {
    held(prepareBatch(rows, nonce(), limit - 1), "no_batch");
  }
  for (const bad of [null, 1, NaN, 0.1, 1e50, String(limit)]) {
    held(prepareBatch([a], nonce(), bad), "no_batch");
    held(review(a.offer, a.signature, null, null, bad), "unresolved");
  }
  held(prepareBatch([a], a.offer.turn, limit - 1), "no_batch");
  held(prepareBatch([a], nonce(), a.offer.opens_us - 1), "no_batch");
  held(prepareBatch([a], nonce(), a.offer.opens_us), "local_preview");
  held(prepareBatch([a], nonce(), limit), "no_batch");
  held(prepareBatch([await accept(offer({ include_cutoff: true }))], nonce(), limit), "local_preview");
});

test("batch ordering is reproducible, stripping, padding and reordering fail", async () => {
  const rows = await Promise.all(Array.from({ length: BATCH_LIMIT }, () => accept(offer())));
  const id = nonce();
  const { batch } = prepareBatch(rows, id, limit - 1);
  assert.equal(batch.entries.length, 64);
  assert.deepEqual(prepareBatch([...rows].reverse(), id, limit - 1).batch, batch);
  held(prepareBatch([...rows, await accept(offer())], id, limit - 1), "no_batch");
  const proof = await local(batch, limit - 1);
  for (const r of rows) held(seen(r, batch, proof), "acceptance_observed");
  for (const entries of [batch.entries.slice(1), [...batch.entries, token()],
    [...batch.entries].reverse(), [batch.entries[0], batch.entries[0]], [], [null]]) {
    held(seen(rows[0], { ...batch, entries }, proof), "unresolved");
  }
  held(seen(rows[0], { ...batch, nonce: nonce() }, proof), "unresolved");
});

test("request exposes the batch commitment, opaque nonce and protocol metadata only", async () => {
  const a = await accept(offer({ clock: stamp.did }));
  const p = prepareBatch([a], nonce(), limit - 1);
  const m = p.request;
  assert.deepEqual(m, machineEnvelopeRequest({
    kind: "receipt", recipient: "urn:agent-guild:review-log:" + p.batch.nonce,
    nonce: p.batch.nonce, payloadSha256: hash({
      protocol: VERSION, act: "coordinator_observed_acceptances", batch: p.batch,
    }), ttlSeconds: 86400,
  }));
  for (const v of [a.offer.turn, a.offer.worker, a.offer.coordinator, a.offer.work_sha256, a.signature,
    String(a.offer.cutoff_us), p.batch.entries[0]]) assert(!canon(m).includes(v));
});

test("pinned issue authentication, message and duration must match, even for signed replies", async () => {
  const a = await accept(offer({ clock: stamp.did }));
  const p = prepareBatch([a], nonce(), limit - 2);
  const t = limit - 1;
  const base = await issued(p, t);
  const invalid = [
    await issued(p, t, {}, other), { ...base, proof: "0".repeat(128) },
    { ...base, envelope_sha256: token() }, { ...base, extra: true },
  ];
  for (const patch of [{ id: "urn:sha256:" + token() }, { issued_at: iso(t).replace("123455", "123") },
    { valid_until: iso(t + ttl + 1) }, { valid_until: iso(t + ttl - 1) },
    { issued_at: iso(t).slice(0, 5) + "02-31" + iso(t).slice(10) },
    { protocol: "elsewhere" }, { issuer: other.did }, { verification: {} }, { version: 2 },
    ...[{ did: other.did }, { caller_proof_verified: false }, { authentication: "x" }]
      .map(s => ({ sender: { ...base.sender, ...s } })),
    ...[{ kind: "message" }, { payload_sha256: token() }, { recipient: "urn:other" },
      { context: { ok: true } }, { nonce: nonce() }].map(m => ({ message: { ...base.message, ...m } }))]) {
    invalid.push(await issued(p, t, patch));
  }
  for (const x of invalid) held(seen(a, p.batch, x), "unresolved");
  const sec = Math.floor(t / 1e6) * 1e6;
  const whole = await issued(p, sec, {
    issued_at: iso(sec).replace(".000000", ""), valid_until: iso(sec + ttl).replace(".000000", ""),
  });
  assert.equal(held(seen(a, p.batch, whole), "acceptance_observed").observed_us, sec);
});

test("wire and offer profile reject ambiguity before taking a signature", async () => {
  const a = offer();
  assert.deepEqual(parseCanonical(bytes(a)), a);
  for (const raw of ['{"q":1,"q":1}', '{"b":0,"a":1}', '[] ', '"ü"', '1.0', '-0',
    '{"q":1e99}', '[]\n', '0'.repeat(65537), "", '{"a":"\\u0061"}']) {
    assert.throws(() => parseCanonical(Buffer.from(raw)));
  }
  for (const patch of [{ extra: true }, { turn: nonce() + "\n" }, { work_sha256: 10 },
    { work_sha256: [token()] }, { worker: lead.did }, { worker: "did:key:z" + "1".repeat(47) },
    { clock: lead.did }, { clock: worker.did }, { clock: "" }, { cutoff_us: 0 },
    { opens_us: a.cutoff_us }, { include_cutoff: 1 }, { include_cutoff: null }]) {
    assert.throws(() => acceptanceBytes({ ...a, ...patch }));
  }
  const r = await accept(a);
  held(seen({ ...r, signature: r.signature + "\n" }), "unresolved");
});

test("a group must leave enough time for its shortest window or no request is prepared", async () => {
  const first = await accept(offer({ clock: stamp.did }));
  const second = await accept(offer({ clock: stamp.did, cutoff_us: limit + 4e6 }));
  const now = limit - 2e6;
  const no = held(prepareBatch([second, first], nonce(), now, 2e6), "insufficient_time");
  assert(!no.batch && !no.request);
  assert.equal(no.timing.last_observation_us, limit - 1);
  const yes = held(prepareBatch([first, second], nonce(), now, 2e6 - 1), "issuer_preview");
  assert.equal(yes.timing.remaining_us, 2e6 - 1);
  held(prepareBatch([second], nonce(), now, 2e6), "issuer_preview");
  for (const n of [-1, "100", 0.5, NaN, null]) held(prepareBatch([second], nonce(), now, n), "no_batch");
  // A delay beyond the estimate leaves one valid signature on the wrong side.
  const record = await issued(yes, limit);
  held(seen(first, yes.batch, record), "outside_window");
  held(seen(second, yes.batch, record), "acceptance_observed");
});
