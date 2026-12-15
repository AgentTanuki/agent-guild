import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { canon, zeroAt, run } from "./verify.mjs";

test("canonical encoding follows the dispatch recipe", () => {
  assert.equal(canon({z:null, b:3.5, a:[null, {x:null, y:"λ"}]}), '{"a":[null,{"y":"λ"}],"b":3.5}');
});

test("zero one field without changing the other occurrence or the original", () => {
  const hash = "ac".repeat(32);
  const original = Buffer.from("λ" + hash + "." + hash);
  const changed = zeroAt(original, 2, hash);
  assert.equal(changed.toString(), "λ" + "0".repeat(64) + "." + hash);
  assert.equal(original.toString(), "λ" + hash + "." + hash);
});

test("reject a shifted offset, an incomplete field and a different digest", () => {
  const field = "3f".repeat(32);
  for (const i of [-1, 0.5, 1, 63, 64, 1e50]) {
    assert.throws(() => zeroAt(Buffer.from(field), i, field));
  }
  assert.throws(() => zeroAt(Buffer.from(field), 0, "f3".repeat(32)));
  assert.throws(() => zeroAt(Buffer.from(field), 0, "3f"));
});

test("source pins checked before parsing", () => {
  assert.throws(() => run(Buffer.alloc(54863), Buffer.alloc(14368)), /source differs/);
  assert.throws(() => run(Buffer.alloc(14368), Buffer.alloc(54863)), /source differs/);
});

const dir = process.env.DISPATCH_8_INPUTS;
test("public pair, two local mutations, swapped and unrelated inputs", { skip: !dir }, () => {
  const [a,b] = ["readings", "statement"].map(file => readFileSync(dir + "/" + file));
  const inputs = [Buffer.from(a), Buffer.from(b)];
  const out = run(a,b);
  assert.deepEqual(out.baseline_failed, []);
  assert.deepEqual(out.controls.map(c => c.failed), [
    ["payload_hash"], ["settlement_digest","statement_hash","hub_signature"]
  ]);
  assert.deepEqual(inputs, [a,b]);
  assert.throws(() => run(b,a), /source differs/);
  for (const raw of [a,b]) {
    raw[0] ^= 1;
    assert.throws(() => run(a,b), /source differs/);
    raw[0] ^= 1;
  }
  assert.deepEqual(out,run(a,b));
});
