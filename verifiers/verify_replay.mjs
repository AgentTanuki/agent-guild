// Check the two fixed public examples offline, including the held-out index 7.
// A downloaded replay file is untrusted data. Never load its paths or URLs.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync, statSync } from "node:fs";
import { checkEventExample } from "./verify_event_reuse.mjs";

const bundle = "e174ffed53f4357e1a543f70d7b2c0d9596f261502839c8deccf4c128de68fb8";
const index = "0723626cd535b8ae47ce2e46c7164b65c2a68d5e4736f7232ba87261c2039756";
const commitment = "9c46ea75b3246eea8697c4bc652b6e456ee1e25ea50ccadc8d2b72b31c86433d";
const hash = bytes => createHash("sha256").update(bytes).digest("hex");

function fixedJSON(path, length, digest) {
  const meta = statSync(path);
  assert(meta.isFile() && meta.size === length, "unexpected file type or size");
  const bytes = readFileSync(path);
  assert.equal(bytes.length, length);
  assert.equal(hash(bytes), digest, "unexpected raw body");
  return JSON.parse(bytes.toString("utf8"));
}

const packed = fixedJSON(process.argv[2] ?? new URL("./handoff/ag-handoff-20261213.json", import.meta.url),
                         13578, bundle);
const summary = fixedJSON(process.argv[3] ?? new URL("./handoff/replay-index.json", import.meta.url),
                          4156, index);

function verify(p, report) {
  for (const d of [p, report]) {
    assert.equal(d.synthetic, true);
    assert.equal(d.authorizes_payment, false);
    assert.equal(d.authorizes_replay, false);
  }
  assert.equal(p.schema, "agent-guild/handoff-replay/v1");
  assert.equal(report.schema, "agent-guild/handoff-replay-index/v1");
  assert.equal(p.bodies.length, 2);
  const [prior, second] = p.bodies.map((r, n) => {
    const bytes = Buffer.from(r.body_base64url, "base64url");
    assert.equal(bytes.toString("base64url"), r.body_base64url);
    assert.equal(bytes.length, r.bytes);
    assert.equal(hash(bytes), r.sha256);
    assert.equal(report.first_party_reads[n].bytes, r.bytes);
    assert.equal(report.first_party_reads[n].sha256, r.sha256);
    return bytes;
  });
  assert.equal(report.first_party_reads[2].sha256, bundle);
  const doc = JSON.parse(second.toString("utf8"));
  const a = checkEventExample(doc, prior); // calls the independent admission and result checker
  const t = JSON.parse(prior.toString("utf8")).trace;
  assert.deepEqual(report.six_receipt_fields, {
    bound_sha256: t.admitted.bound_sha256, binding_receipt_id: t.admitted.binding_receipt_id,
    presented_sha256: t.changed_request.presented_sha256, conflict_id: t.changed_request.conflict_id,
    result_sha256: t.after_lost_reply.result_sha256, result_receipt_id: t.after_lost_reply.result_receipt_id,
  });
  assert.equal(a.comparison_id, p.verification.comparison_id);
  assert.deepEqual(p.verification, report.calculation);

  const rows = p.verification.rows;
  assert.deepEqual(rows.map(r => r.log_index), [0, 1, 7]);
  for (const r of rows) {
    const event = Buffer.alloc(96);
    event.writeBigUInt64BE(8453n, 24);
    event.fill(0x11, 32, 64);
    event.writeBigUInt64BE(BigInt(r.log_index), 88);
    assert.equal(hash(event), r.event_sha256);
    const id = hash(["agent-guild/handoff-allocation/v1", doc.first.admission.binding_receipt_id,
                     hash(event)].join("\n"));
    assert.equal(id, r.allocation_id);
    assert.equal(id === a.allocation_id, r.same_allocation);
  }
  assert.equal(new Set(rows.map(r => r.allocation_id)).size, 3);
  assert.equal(hash(Buffer.from(rows[2].allocation_id, "ascii")), commitment);
  assert.equal(p.prior_commitment.sha256, commitment);
  assert.equal(report.prior_commitment.sha256, commitment);
}

verify(packed, summary);
const mutations = [
  p => p.bodies.reverse(),
  p => { p.bodies[0].bytes++; },
  p => { p.bodies[1].body_base64url += "="; },
  (p, i) => { p.verification.rows[0].same_allocation = i.calculation.rows[0].same_allocation = false; },
  (p, i) => { p.verification.rows[1].event_sha256 = i.calculation.rows[1].event_sha256 = "0".repeat(64); },
  (p, i) => { p.verification.rows[2].log_index = i.calculation.rows[2].log_index = 8; },
  (p, i) => { i.six_receipt_fields.result_sha256 = i.six_receipt_fields.bound_sha256; },
  p => { p.authorizes_payment = true; },
  p => { p.prior_commitment.sha256 = "0".repeat(64); },
];
for (const change of mutations) {
  const p = structuredClone(packed);
  const i = structuredClone(summary);
  change(p, i);
  assert.throws(() => verify(p, i), assert.AssertionError);
}
console.log(JSON.stringify({
  synthetic: true, archive_sha256: bundle, index_sha256: index,
  same_allocation: [true, false, false], index_7_commitment_matches: true,
  negative_controls: mutations.length, posting_order_verified: false, execution_verified: false,
  settlement_verified: false, delivery_verified: false, authorizes_payment: false, authorizes_replay: false,
}));
