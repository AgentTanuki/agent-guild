// Recheck the eight synthetic data rows with Node 20+ and no third-party modules.
import { readFileSync } from "node:fs";
import { createHash } from "node:crypto";
import { strict as assert } from "node:assert";

const raw = readFileSync(new URL("example.json", import.meta.url));
const hash = (...parts) => parts.reduce((h, x) => h.update(x), createHash("sha256")).digest();
assert.equal(hash(raw).toString("hex"), "0e72f3abb6e3957c62cfd39e8dcd48dddf968904ab8f156b16d1deeda1ffa601");
const doc = JSON.parse(raw);
const canonical = x => {
  if (Array.isArray(x)) return "[" + x.map(canonical).join(",") + "]";
  if (x === null || typeof x !== "object") return JSON.stringify(x);
  return "{" + Object.keys(x).sort().map(k => JSON.stringify(k) + ":" + canonical(x[k])).join(",") + "}";
};
const until = Buffer.alloc(8);
until.writeBigUInt64BE(BigInt(doc.valid_until));
const bind = (body, context = doc.context_ascii) =>
  hash("agent-guild/worker-price/1\n", hash(context), until, canonical(body)).toString("hex");

const fees = ["may_charge", "unknown", "verified_free"];
const results = {};
for (const [name, sample] of Object.entries(doc.cases)) {
  const { original, received, expected_digest_hex: digest, local_observation: local, now } = sample;
  const staged = { attempts: [{ status_fee: "unknown", ...original }] };
  assert.equal(bind(staged), digest);
  assert.notEqual(bind(staged, "synthetic/order-2/v1"), digest);
  let result = null;
  if (now + doc.clock_error < doc.valid_until && bind(received) === digest) {
    const fee = fees.find(k => k === staged.attempts[0].status_fee || k === (local ?? "unknown"));
    result = { attempts: [{ ...original, status_fee: fee }] };
  }
  assert.deepEqual(result, sample.to_reconcile);
  results[name] = result?.attempts[0].status_fee ?? null;
}
assert.deepEqual(results, {
  dropped_field: null, clock_margin: null, both_checked: "verified_free",
  different_access: "unknown", older_parent: "unknown", parent_metered: "may_charge",
  refund_pending: "verified_free", worker_metered: "may_charge",
});
console.log(JSON.stringify(results));
