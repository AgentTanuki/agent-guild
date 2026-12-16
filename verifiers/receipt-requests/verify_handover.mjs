// Independent pin calculation on public examples only. No installs or network.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";

const bytes = readFileSync(new URL("./vectors.json", import.meta.url));
const sha = value => createHash("sha256").update(value).digest();
assert.equal(sha(bytes).toString("hex"), "99f5a912d466284cb8e67bd8515177ce4fe5f94c69bc1408d15d8ad84069049a");
const { A, B } = JSON.parse(bytes).requests;
function pin(req) {
  const fields = ["@method", "@target-uri", "accept", "accept-encoding", "content-type", "body"];
  const hash = createHash("sha256").update("agent-guild/http-request/v1\n", "ascii");
  for (const key of fields) hash.update(sha(Buffer.from(req[key], "utf8")));
  return hash.digest("hex");
}

const pa = pin(A), pb = pin(B);
assert.equal(pa, "2801f1bbf84d90cc14948594071e4a139210a0097d5ef6f61b8eae832f7cb9c5");
assert.equal(pb, "516a55219f1b25139e11964dc62c1efd32996174507e1a171d3d1a6dc545cd56");
assert.equal(A.body, B.body);
assert.notEqual(pa, pb);

// Sorting by name is stable here. Sorting the complete pairs changes B to A.
const t = "@target-uri";
const b = new URL(B[t]);
b.searchParams.sort();
assert.equal(b.href, B[t]);
const [base, query] = B[t].split("?");
const changed = { ...B, [t]: base + "?" + query.split("&").sort().join("&") };
assert.deepEqual(changed, A);
assert.notEqual(pin(changed), pb);

// A separate failure: a one-key query can be re-encoded even without reordering.
const prior = { ...B, [t]: base + "?item=a%20b~" };
const u = new URL(prior[t]);
u.searchParams.sort();
assert.equal(u.href, base + "?item=a+b%7E");
assert.notEqual(pin(prior), pin({ ...prior, [t]: u.href }));

function* orders(xs) {
  if (!xs.length) return yield [];
  for (let i = 0; i < xs.length; i++) {
    for (const tail of orders(xs.filter((_, j) => j !== i))) yield [xs[i], ...tail];
  }
}
const pins = [];
for (const items of orders(["a", "b", "c", "d", "e", "f"])) {
  pins.push(pin({ ...A, [t]: base + "?item=" + items.join("&item=") }));
}
assert.equal(new Set(pins).size, 720);
console.log(JSON.stringify({
  synthetic: true, request_pins: { A: pa, B: pb }, by_name_preserved_B: true,
  full_pair_sort: "hold_original", re_encoded: "hold_original",
  distinct: pins.length, ordered_list_sha256: sha(pins.join("\n")).toString("hex"),
  authorizes_payment: false, authorizes_replay: false
}));

// A second set has six distinct pairs with three repeated names.
const multi = { direct: [], by_name: [], by_pair: [] };
for (const parts of orders(["a=1", "a=2", "b=1", "b=2", "c=1", "c=2"])) {
  const url = new URL(base + "?" + parts.join("&"));
  multi.direct.push(pin({ ...A, [t]: url.href }));
  url.searchParams.sort();
  multi.by_name.push(pin({ ...A, [t]: url.href }));
  multi.by_pair.push(pin({ ...A, [t]: base + "?" + parts.slice().sort().join("&") }));
}
const results = {};
for (const [method, values] of Object.entries(multi)) {
  const freqs = new Map();
  for (const p of values) freqs.set(p, 1 + (freqs.get(p) ?? 0));
  results[method] = {
    distinct: freqs.size,
    same: values.filter((p, i) => p === multi.direct[i]).length,
    largest_group: Math.max(...freqs.values()),
    ordered_list_sha256: sha(values.join("\n")).toString("hex"),
  };
}
assert.deepEqual(Object.values(results).map((r) => r.distinct), [720, 8, 1]);
console.log(JSON.stringify({ synthetic: true, node: process.version, inputs: 720, results }));
