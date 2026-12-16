// Independent check of this directory's fixed synthetic example only.
// No downloaded keys or objects. No network or private key.
import { readFileSync } from "node:fs";
import { strict as assert } from "node:assert";
import { createHash, createPublicKey, verify } from "node:crypto";

const data = JSON.parse(readFileSync(new URL("./sample.json", import.meta.url), "utf8"));
assert.equal(data.synthetic, true);
const seller = createPublicKey({
  key: { kty: "OKP", crv: "Ed25519", x: Buffer.from(data.public_key, "hex").toString("base64url") },
  format: "jwk",
});

function bind(context) {
  const h = createHash("sha256").update("agent-guild/status-binding/1\n");
  for (const field of ["seller", "principal", "order", "status_id", "target", "quote_digest"]) {
    const value = Buffer.from(context[field], field === "quote_digest" ? "hex" : "utf8");
    const size = Buffer.alloc(4);
    size.writeUInt32BE(value.length);
    h.update(field + "\0").update(size).update(value);
  }
  return h.digest("hex");
}

function intact(doc, context = data.context) {
  if (doc.binding_sha256 !== bind(context)) return false;
  const sorted = Object.fromEntries(Object.entries(doc.status_read).sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0));
  const payload = JSON.stringify({ binding_sha256: doc.binding_sha256, status_read: sorted });
  return verify(null, Buffer.from("agent-guild/status-read/1\n" + payload),
                seller, Buffer.from(doc.signature, "hex"));
}

for (const name of ["example", "priced", "closed"]) assert.ok(intact(data[name]));
const doc = data.example;
let changed = 0;
for (const key of Object.keys(doc.status_read)) {
  const clone = structuredClone(doc);
  delete clone.status_read[key];
  assert.equal(intact(clone), false);
  changed++;
}
for (const key of Object.keys(data.context)) {
  assert.equal(intact(doc, { ...data.context, [key]: data.context[key] + "aa" }), false);
  changed++;
}
const terms = doc.status_read;
assert.equal(terms.fee_atomic, "0");
assert.equal(terms.first_after_expiry_atomic, "1000");
assert.equal(terms.expires_at - terms.starts_at, 60);
assert.equal(data.priced.status_read.fee_atomic, "1000");
assert.equal(data.closed.status_read.first_after_expiry_atomic, "unavailable");
console.log(JSON.stringify({ signatures: 3, changes_rejected: changed, binding: bind(data.context),
                             authorizes_payment: false, authorizes_read: false }));
