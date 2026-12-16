// Independent reader for one synthetic acceptance. No signer or network.
// Do not accept the proof provider as the source of the trusted commitment.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";

const data = JSON.parse(readFileSync(new URL("./retained.json", import.meta.url), "utf8"));
const hash = (...chunks) => {
  const stream = createHash("sha256");
  for (const chunk of chunks) stream.update(chunk);
  return stream.digest();
};
function bytes(s) {
  assert.equal(typeof s, "string");
  assert.match(s, /^[0-9a-f]{64}$/);
  return Buffer.from(s, "hex");
}
function present(entry, header, proof, expected) {
  const {scope, head, size, root} = header;
  bytes(scope); bytes(head); bytes(root); bytes(expected);
  assert.ok(Number.isSafeInteger(size) && size >= 1 && size <= 256);
  const envelope = ["ag.refund_split.v1", ["witness-archive-v1", scope, head, size, root]];
  if (hash(JSON.stringify(envelope)).toString("hex") !== expected) return false;
  let index = proof.index;
  assert.ok(Number.isSafeInteger(index) && index >= 0 && index < size);
  const path = proof.siblings;
  assert.ok(Array.isArray(path) && path.length <= 8);
  // Climb level by level, carrying an unpaired rightmost node straight up.
  let width = size, n = 0, result = hash(Buffer.of(0), bytes(entry));
  while (width > 1) {
    if ((index ^ 1) < width) {
      if (n >= path.length) return false;
      const other = bytes(path[n++]);
      result = index & 1 ? hash(Buffer.of(1), other, result) : hash(Buffer.of(1), result, other);
    }
    index >>= 1;
    width = Math.ceil(width / 2);
  }
  return n === path.length && result.toString("hex") === root;
}

const pinned = "460771612abcc535a9bdb8aac8118e50b3781cf5c9c4f5a3a5c8908c8ce4155f";
const {snapshot, candidate_receipts: [mine, peer], proof} = data;
assert.equal(data.synthetic, true);
assert.equal(data.separate_test_pin, pinned);
assert.ok(present(mine, snapshot, proof, pinned));
assert.ok(!present(peer, snapshot, proof, pinned));
assert.ok(!present(mine, snapshot, {...proof, index: 0}, pinned));
assert.ok(!present(mine, snapshot, {...proof, siblings: proof.siblings.slice(1)}, pinned));
assert.ok(!present(mine, {...snapshot, size: 4}, proof, pinned));
assert.ok(!present(mine, snapshot, proof, "0".repeat(64)));
console.log(JSON.stringify({accepted_in_snapshot: 1, mismatches: 5, retry: false, payment: false}));
