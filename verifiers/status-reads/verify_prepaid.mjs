// Cross-check only these fixed ASCII examples. Never accept caller-supplied keys here.
import { readFileSync } from "node:fs";
import { strict as assert } from "node:assert";
import { createHash, createPublicKey, verify } from "node:crypto";

const data = JSON.parse(readFileSync(new URL("./prepaid.json", import.meta.url), "utf8"));
assert.equal(data.synthetic, true);
const key = createPublicKey({
  key: { kty: "OKP", crv: "Ed25519", x: Buffer.from(data.signer, "hex").toString("base64url") },
  format: "jwk",
});
const sha = s => createHash("sha256").update(s).digest("hex");
const sorted = x => x && typeof x === "object"
  ? Object.fromEntries(Object.keys(x).sort().map(k => [k, sorted(x[k])]))
  : x;
function encoded(kind, fields) {
  return Buffer.from("agent-guild/prepaid-status/1/" + kind + "\n" + JSON.stringify(sorted(fields)));
}
let signatures = 0, mutations = 0;
function signed(kind, record) {
  const {fields, signature} = record;
  const bytes = encoded(kind, fields), sig = Buffer.from(signature, "hex");
  assert(verify(null, bytes, key, sig));
  signatures++;
  for (const name of Object.keys(fields)) {
    const changed = structuredClone(fields);
    delete changed[name];
    assert(!verify(null, encoded(kind, changed), key, sig));
    mutations++;
  }
  return sha(bytes);
}
const terminal = sha('{"job":"fictional","revision":1,"state":"complete"}');
const balances = {};
for (const [example, repeat] of [["free", 0], ["priced", 1]]) {
  const doc = data[example];
  const p = doc.policy.fields, pin = signed("policy", doc.policy);
  assert(p.terminal_immutable && p.status_idempotent);
  assert.equal(p.ledger_sha256, sha("fictional ledger"));
  assert.equal(p.status_fee.unit, "prepaid_credit");
  assert.equal(p.status_fee.credits_per_read, 1);
  assert.equal(p.status_fee.terminal_repeat, repeat ? "charged_each_read" : "free_same_revision");
  assert.equal(doc.receipts.length, 2);
  const path = [3];
  doc.receipts.forEach((r, i) => {
    signed("receipt", r);
    const row = r.fields, debit = i ? repeat : 1;
    assert.equal(row.policy_sha256, pin);
    assert.equal(row.read_sha256, sha("read-" + i));
    assert.equal(row.terminal_sha256, terminal);
    assert.equal(row.sequence, 41 + i);
    assert.equal(row.balance_before, path[i]);
    assert.equal(row.credits_debited, debit);
    assert.equal(row.cap_credits, debit);
    assert.equal(row.balance_after, path[i] - debit);
    path.push(row.balance_after);
  });
  balances[example] = path;
}
console.log(JSON.stringify({signatures, mutations, balances, authorizes_read:false}));
