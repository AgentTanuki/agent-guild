// SPDX-License-Identifier: Apache-2.0
import { test } from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { observation, compare, policy, Refusal } from "./compare.mjs";

const K = "drop-keys/v1", P = "drop-paths/v1";
const hash = text => createHash("sha256").update(text).digest("hex");
const item = (input, recipe = P, list = ["/now"]) => ({ input, recipe, list });

for (const [text, recipe, names, kept] of [
  [' {"z":4,"10":0,"2":0, "a": 1} ', K, [], '{"10":0,"2":0,"a":1,"z":4}'],
  ['{"｡":"1","😀":"2"}', K, [], '{"😀":"2","｡":"1"}'],
  ['{"a/b":{"~1":0,"/":1}}', P, ["/a~1b/~01"], '{"a/b":{"/":1}}'],
  ['{"":{"":2},"nowhere":1}', P, ["//"], '{"":{},"nowhere":1}'],
  ['[1,{"k":0},{"k":2}]', P, ["/1/k"], '[1,{},{"k":2}]'],
  ['{"01":2}', P, ["/01"], '{}'],
  ['{"now":3,"t":[{"now":1,"nowhere":5}]}', K, ["now"], '{"t":[{"nowhere":5}]}'],
  ['{"__proto__":true,"constructor":0}', P, ["/missing/0"], '{"__proto__":true,"constructor":0}'],
  ['[1.50,1E2,-0,5e-0002,1e400,99999999999999999999]', P, [],
   '[1.50,1E2,-0,5e-0002,1e400,99999999999999999999]'],
  ['["\\u00e9","a\\u000b\\u000a","\\ud83d\\ude00","\\/","\\\\","\\""]', K, [],
   '["é","a\\u000b\\n","😀","/","\\\\","\\""]'],
  ['{"now":3,"\\u0078":5}', P, ["/now", "/now/x"], '{"x":5}']
]) test("keeps expected bytes for " + kept, () => {
  const result = observation(Buffer.from(text), recipe, names);
  assert.deepEqual(result, { recipe, list: names, raw_sha256: hash(text),
    semantic_sha256: hash(kept), bytes: Buffer.byteLength(kept) });
});

test("different rule, same bytes", () => {
  const report = compare(item('{"now":1}'), item('{"now":1}', K, ["now"]));
  assert.equal(report.state, "not_comparable");
  assert.equal(report.same_bytes, true);
  assert.equal(report.left.semantic_sha256, report.right.semantic_sha256);
  assert.equal(report.authorizes_payment || report.authorizes_retry || report.proves_delivery, false);
});
test("a changed rule or list prevents comparison", () => {
  assert.equal(compare(item("{}"), item("{}", P, ["/then"])).state, "not_comparable");
  assert.deepEqual(policy(K, ["z", "a", "a"]), { recipe: K, list: ["a", "z"] });
});
test("the amount due now belongs to the quote", () => {
  const a = '{"now":5,"due":{"now":10}}', b = '{"now":6,"due":{"now":20}}';
  const hidden = compare(item(a, K, ["now"]), item(b, K, ["now"]));
  assert.equal(hidden.state, "same_projection");
  assert.equal(hidden.same_bytes, false);
  assert.equal(compare(item(a), item(b)).state, "different_projection");
});
test("an excluded leaf does not conceal invalid Unicode", () => {
  assert.throws(() => observation('{"now":"\\ud800","id":7}', K, ["now"]), Refusal);
  assert.throws(() => observation('{"now":{"x":"\\ud800"}}', P, ["/now"]), Refusal);
});
test("no implicit string normalization", () => {
  assert.equal(compare(item('"é"'), item('"e\\u0301"')).state, "different_projection");
});
test("Refuse malformed JSON, even within excluded fields", () => {
  for (const input of [
    "", " ", "\ufeff1", "true false", "undefined", "+0", ".5", "01", "[1,]", "[,1]", "[1.e4]",
    "1e", "Infinity", "NaN", "{x:1}", '{"x":0,}', '{"x" 3}', '{"x":1 "x":2}', '{"x":1,"\\u0078":1}',
    '{"now":{"a":1,"a":1}}', '{"now":0,"now":0}', '{"now":NaN}', '{"\\ud800":0}', '"\\u0"','"\\q"',
    '"a\tb"', '"a\\', '"\\udc01"', '"\ud800"', Buffer.from([34, 0xc0, 0xaf, 34]),
    Buffer.from([34, 0xed, 0xa0, 0x80, 34]), Buffer.from([0xef, 0xbb, 0xbf, 49])
  ]) assert.throws(() => observation(input, K, ["now"]), Refusal);
});
test("unknown policy and unsupported paths", () => {
  for (const [recipe, list] of [[K, [""]], [K, ["\ud800"]], [P, [""]], [P, ["now"]], [P, ["/~2"]],
    [P, ["/a~"]], [P, ["/0"]], [P, ["/00/k"]], [P, ["/٢/k"]], [K, [null]], [K, "now"], ["v2", []]]) {
    assert.throws(() => observation('[{"k":2}]', recipe, list), Refusal);
  }
});
test("resource limits", () => {
  for (const input of ["[".repeat(65) + "0" + "]".repeat(65), "[" + "1,".repeat(65535) + "1]",
    " ".repeat(1048576) + "0", Buffer.alloc(1048577)])
    assert.throws(() => observation(input, P, []), Refusal);
  for (const entries of [new Array(65).fill("k"), ["a".repeat(1025)]])
    assert.throws(() => policy(K, entries), Refusal);
  assert.equal(observation("[".repeat(64) + "0" + "]".repeat(64), K, []).bytes, 129);
});
