// Local review assignments only. No key storage, signing, fetch, settlement
// or permission to spend. Input objects must be plain, validated JSON.
// Wire readers should enforce byte limits and use parseCanonical first.
import { createHash, createPublicKey, verify } from "node:crypto";
import { canon, publicKeyFromDid, verifyMachineEnvelope } from "./agentguild_verify.mjs";

export const VERSION = "agent-guild/review-window/v1";
export const BATCH_LIMIT = 64;
export const TTL_SECONDS = 86400;
const TTL = TTL_SECONDS * 1e6;
const LOWER = 1000000000000000;
const UPPER = 8000000000000000;
const FIELDS = ["coordinator", "worker", "turn", "work_sha256", "clock",
  "opens_us", "cutoff_us", "include_cutoff"];
const TOKEN = /^[a-f0-9]{32}$/;
const DIGEST = /^[a-f0-9]{64}$/;
const SIGNATURE = /^[a-f0-9]{128}$/;
const DID = /^did:key:z[1-9A-HJ-NP-Za-km-z]{47}$/;
const HEX = Buffer.from("302a300506032b6570032100", "hex");

function check(ok, reason) {
  if (!ok) throw new Error(reason);
}
function exact(obj, names) {
  return !!obj && typeof obj === "object" && !Array.isArray(obj) &&
    Object.getPrototypeOf(obj) === Object.prototype && Object.keys(obj).length === names.length &&
    names.every(name => Object.hasOwn(obj, name));
}
function matches(pattern, val) {
  return typeof val === "string" && val.length <= 160 &&
    pattern.exec(val)?.[0] === val;
}
function validTime(n) {
  return Number.isSafeInteger(n) && n >= LOWER && n < UPPER;
}
function key(id) {
  check(matches(DID, id), "key");
  const raw = publicKeyFromDid(id);
  check(raw.length === 32, "key");
  return createPublicKey({ key: Buffer.concat([HEX, raw]), format: "der", type: "spki" });
}
function bytes(data) { return Buffer.from(canon(data), "utf8"); }
function hash(data) { return createHash("sha256").update(bytes(data)).digest("hex"); }
function verifies(did, message, signature) {
  return matches(SIGNATURE, signature) && verify(null, message, key(did), Buffer.from(signature, "hex"));
}

export function parseCanonical(raw) {
  // This transport profile is deliberately narrow. Require compact canonical
  // ASCII JSON. Duplicate keys and alternate numeric spellings cannot pass.
  check(Buffer.isBuffer(raw) && raw.length > 0 && raw.length <= 65536 &&
    raw.every(c => c >= 32 && c <= 126), "wire");
  const obj = JSON.parse(raw.toString("ascii"));
  check(bytes(obj).equals(raw), "wire");
  return obj;
}

function rules(offer) {
  check(exact(offer, FIELDS) && matches(TOKEN, offer.turn) &&
    matches(DIGEST, offer.work_sha256) && validTime(offer.opens_us) &&
    validTime(offer.cutoff_us) && offer.opens_us < offer.cutoff_us &&
    typeof offer.include_cutoff === "boolean", "offer");
  key(offer.coordinator);
  key(offer.worker);
  if (offer.clock !== "coordinator") key(offer.clock);
  check(new Set([offer.coordinator, offer.worker, offer.clock]).size === 3, "roles");
}

function at(offer, us) {
  if (us < offer.opens_us) return "early";
  if (us > offer.cutoff_us || (us === offer.cutoff_us && !offer.include_cutoff)) return "outside";
  return "within";
}

// Signing these bytes is an explicit acceptance of one local review duty.
// An agent must decide separately whether it wants the duty.
export function acceptanceBytes(offer) {
  rules(offer);
  return bytes({ protocol: VERSION, act: "accept_local_review_only", offer });
}
function member(offer, signature) {
  check(verifies(offer.worker, acceptanceBytes(offer), signature), "worker");
  return hash({ protocol: VERSION, act: "accepted_review", offer, signature });
}
function roster(batch) {
  check(exact(batch, ["coordinator", "clock", "nonce", "entries"]) &&
    matches(TOKEN, batch.nonce) && Array.isArray(batch.entries) &&
    batch.entries.length > 0 && batch.entries.length <= BATCH_LIMIT, "batch");
  for (let i = 0; i < batch.entries.length; ++i) {
    const v = batch.entries[i];
    check(matches(DIGEST, v) && (i === 0 || batch.entries[i - 1] < v), "entries");
  }
  key(batch.coordinator);
  if (batch.clock !== "coordinator") key(batch.clock);
  check(batch.coordinator !== batch.clock, "roles");
}
function sealed(batch) {
  return hash({ protocol: VERSION, act: "coordinator_observed_acceptances", batch });
}
function options(batch) {
  return {
    kind: "receipt", recipient: "urn:agent-guild:review-log:" + batch.nonce,
    nonce: batch.nonce, ttl_seconds: TTL_SECONDS, payload_sha256: sealed(batch),
  };
}
function state(reason, extra = {}) {
  return { version: VERSION, decision: "hold", reason, authorized_actions: [],
    requests_sent: 0, new_reads: 0, proves_completion: false, proves_payment: false,
    may_blame_worker: false, ...extra };
}

// Both alternatives require the same worker consent. Select the clock in
// the original agreement, never from the receipt being examined.
export function prepareBatch(rows, nonce, nowUs, reserveUs = 0) {
  try {
    check(Array.isArray(rows) && rows.length > 0 && rows.length <= BATCH_LIMIT &&
      validTime(nowUs) && matches(TOKEN, nonce) && Number.isSafeInteger(reserveUs) &&
      reserveUs >= 0 && reserveUs <= UPPER, "input");
    const { coordinator, clock } = rows[0].offer;
    let latest = UPPER;
    const turns = new Set();
    const entries = [];
    for (const row of rows) {
      check(exact(row, ["offer", "signature"]), "row");
      const { offer, signature } = row;
      const digest = member(offer, signature);
      check(offer.coordinator === coordinator && offer.clock === clock &&
        !turns.has(offer.turn) && nonce !== offer.turn && at(offer, nowUs) === "within", "window");
      latest = Math.min(latest, offer.cutoff_us - (offer.include_cutoff ? 0 : 1));
      turns.add(offer.turn);
      entries.push(digest);
    }
    const batch = { coordinator, clock, nonce, entries: entries.sort() };
    roster(batch);
    // Time until the end of the narrowest overlapping window. Only a
    // caller-supplied allowance for processing, transport and clock error.
    const timing = { last_observation_us: latest, remaining_us: latest - nowUs, reserve_us: reserveUs };
    if (latest - nowUs < reserveUs) return state("insufficient_time", { timing });
    if (clock === "coordinator") return state("local_preview", { timing, batch });
    return state("issuer_preview", { timing, batch, request: options(batch) });
  } catch {
    return state("no_batch");
  }
}

// A local clock can be economical when the parties already trust one another.
// Only the coordinator provides the time. No third-party time is implied.
export function localObservationBytes(batch, observedUs) {
  roster(batch);
  check(batch.clock === "coordinator" && validTime(observedUs), "clock");
  return bytes({ protocol: VERSION, act: "local_observation", observed_us: observedUs, batch });
}

function micros(s) {
  check(matches(/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{6})?\+00:00$/, s), "time");
  const base = s.slice(0, 19);
  const date = new Date(base + "Z");
  check(date.toISOString().slice(0, 19) === base, "time");
  const n = date.getTime() * 1000 + (s[19] === "." ? Number(s.slice(20, 26)) : 0);
  check(validTime(n), "time");
  return n;
}

function issued(batch, proof, nowUs) {
  check(exact(proof, ["type", "version", "id", "protocol", "issuer", "issued_at", "valid_until",
    "sender", "message", "attestation_scope", "verification", "proof", "envelope_sha256"]) &&
    proof.verification?.suite === "eddsa-jcs-2022" && proof.issuer === batch.clock && proof.version === 1 &&
    matches(SIGNATURE, proof.proof) && matches(DIGEST, proof.envelope_sha256), "issuer");
  const msg = options(batch);
  delete msg.ttl_seconds;
  const sender = { did: batch.coordinator, authentication: "agent-guild/caller-proof/v1",
    caller_proof_verified: true };
  check(exact(proof.sender, Object.keys(sender)) && exact(proof.message, Object.keys(msg)) &&
    canon(proof.sender) === canon(sender) && canon(proof.message) === canon(msg), "body");
  check(proof.id === "urn:sha256:" + hash({ protocol: proof.protocol,
    sender: batch.coordinator, message: msg }), "identity");
  const start = micros(proof.issued_at), end = micros(proof.valid_until);
  check(end === start + TTL && start <= nowUs && nowUs < end, "validity");
  const v = verifyMachineEnvelope(proof, { expectedIssuer: batch.clock,
    now: new Date(Math.floor(nowUs / 1000)) });
  check(v.valid && v.issuerMatches && v.senderDid === batch.coordinator, "issuer");
  return start;
}

function local(batch, proof, nowUs) {
  check(exact(proof, ["observed_us", "signature"]) && validTime(proof.observed_us) &&
    proof.observed_us <= nowUs && nowUs < proof.observed_us + TTL &&
    verifies(batch.coordinator, localObservationBytes(batch, proof.observed_us), proof.signature), "clock");
  return proof.observed_us;
}

// The offer is the verifier's independently retained agreement. Missing,
// expired or conflicting evidence stays unresolved. An out-of-window
// observation cannot exclude a different, timely acknowledgment.
export function review(offer, signature, batch, proof, nowUs) {
  try {
    rules(offer);
    check(validTime(nowUs), "time");
    if (signature == null) return state("assignment_only");
    const id = member(offer, signature);
    if (batch == null && proof == null) return state("signature_only");
    roster(batch);
    check(batch.coordinator === offer.coordinator && batch.clock === offer.clock &&
      batch.nonce !== offer.turn && batch.entries.includes(id), "membership");
    const kind = offer.clock === "coordinator" ? "coordinator" : "issuer";
    const when = kind === "coordinator" ? local(batch, proof, nowUs) : issued(batch, proof, nowUs);
    const window = at(offer, when);
    return state(window === "within" ? "acceptance_observed" : "outside_window", {
      clock: kind, observed_us: when, window, statement_sha256: id,
      batch_sha256: sealed(batch), observed_entries: batch.entries.length,
    });
  } catch {
    return state("unresolved");
  }
}
