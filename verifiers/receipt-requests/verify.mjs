// Independent Node reader for the bundled data only. No installation or I/O outside it.
import assert from "node:assert/strict";
import { createHash, createPublicKey, verify } from "node:crypto";
import { readFileSync } from "node:fs";

const fp = new URL("./vectors.json", import.meta.url);
const raw = readFileSync(fp);
const hash = (value, format = "hex") => createHash("sha256").update(value).digest(format);
const digest = text => "sha-256=:" + hash(Buffer.from(text, "utf8"), "base64") + ":";
assert.equal(hash(raw), "99f5a912d466284cb8e67bd8515177ce4fe5f94c69bc1408d15d8ad84069049a");
const d = JSON.parse(raw);
const pin = "bFUsgG7GK0u9oTzt4A/awtPVXQeKHBzRtf3LB4dvE0s=";
const publicKey = createPublicKey({
  format: "jwk",
  key: { kty: "OKP", crv: "Ed25519", x: Buffer.from(pin, "base64").toString("base64url") },
});
assert.equal(d.synthetic, true);
assert.equal(d.public_key, pin);
assert.ok(1797292800 <= d.as_of && d.as_of < 1797292980);

const meta = ';created=1797292800;expires=1797292980;nonce="fixture-29";keyid="demo-issuer";alg="ed25519"';
const covered = ["@status", "content-type", "content-digest", "example-call-id", "example-event"];
const related = ["@method", "@target-uri", "accept", "accept-encoding", "content-type", "content-digest"];

function check(label, request, response) {
  const p = d.proofs[label];
  const names = [];
  const lines = [];
  function add(headers, keys, suffix) {
    for (const k of keys) {
      const id = JSON.stringify(k) + suffix;
      names.push(id);
      const value = k === "content-digest" ? digest(headers.body) : headers[k];
      lines.push(id + ": " + value);
    }
  }
  add(response, covered, "");
  if (label === "bound") add(request, related, ";req");
  const params = "(" + names.join(" ") + ")" + meta;
  assert.equal(p.signature_input, label + "=" + params);
  lines.push('"@signature-params": ' + params);
  const bytes = Buffer.from(lines.join("\n"), "ascii");
  if (request === d.requests.A && response === d.response) {
    assert.equal(hash(bytes), p.signature_base_sha256);
    assert.equal(bytes.toString(), p.signature_base);
  }
  const prefix = label + "=:";
  assert.ok(p.signature.startsWith(prefix) && p.signature.endsWith(":"));
  const sig = Buffer.from(p.signature.slice(prefix.length, -1), "base64");
  return verify(null, bytes, publicKey, sig);
}

assert.equal(digest(d.response.body), d.content_digest.response);
assert.equal(digest(d.requests.A.body), d.content_digest.request);
assert.equal(digest(d.requests.B.body), d.content_digest.request);
const results = {};
for (const label of ["summary", "bound"]) {
  const flags = [];
  for (const request of [d.requests.A, d.requests.B]) {
    flags.push(check(label, request, d.response));
    assert.equal(check(label, request, { ...d.response, body: '{"ok": true}\n' }), false);
    assert.equal(check(label, request, { ...d.response, "example-event": "demo-chain:demo-tx:8" }), false);
  }
  assert.deepEqual(flags, [true, label === "summary"]);
  results[label] = flags;
}
console.log(JSON.stringify({ verified: results, authorizes_payment: false, authorizes_replay: false }));
