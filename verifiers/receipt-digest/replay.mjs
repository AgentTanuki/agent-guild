// SPDX-License-Identifier: Apache-2.0
// Input is the peer's single pinned fixture. No URLs or downloaded code run.
import { readSync } from "node:fs";
import { createHash } from "node:crypto";
import { isDeepStrictEqual } from "node:util";
import { observation, policy, Refusal } from "./compare.mjs";

const pin = "c5c436f4ce841e45fc26a040625a68c4cf542923117eebc8c270251d0188f540";
const buf = Buffer.alloc(6266);
let end = 0;
while (end < buf.length) {
  const n = readSync(0, buf, end, buf.length - end, null);
  if (!n) break;
  end += n;
}
const bytes = buf.subarray(0, end);
if (createHash("sha256").update(bytes).digest("hex") !== pin) {
  throw new Error("Expected the unchanged 14-row input at 1d2083a");
}

function run(roundTrip) {
  const failed = [], matches = [];
  const { vectors } = JSON.parse(bytes.toString("utf8"));
  for (const [i, sample] of vectors.entries()) {
    function digest(text) {
      if (roundTrip) {
        // Control. Keep all other checks including validation of Unicode.
        try { text = JSON.stringify(JSON.parse(text)); }
        catch (err) {
          if (err instanceof SyntaxError) throw new Refusal("control syntax");
          throw err;
        }
      }
      return observation(text, sample.recipe, sample.list).semantic_sha256;
    }
    let pass;
    switch (sample.kind) {
      case "MUST-MATCH": {
        const [a, b] = sample.payloads.map(digest);
        pass = a === sample.sha256 && b === sample.sha256;
        matches.push({ row: i + 1, recipe: sample.recipe, list: policy(sample.recipe, sample.list).list,
          digest: a, pair_agrees: a === b });
        break;
      }
      case "MUST-DIFFER": {
        const [a, b] = sample.pair.map(digest);
        pass = a !== b;
        break;
      }
      case "MUST-REFUSE":
        pass = false;
        try { digest(sample.payload); }
        catch (err) {
          if (!(err instanceof Refusal)) throw err;
          pass = true;
        }
        break;
      case "COMPARABLE":
      case "NOT-COMPARABLE": {
        const [a, b] = sample.rows.map(([recipe, list]) => policy(recipe, list));
        pass = isDeepStrictEqual(a, b) === (sample.kind === "COMPARABLE");
        break;
      }
      default: throw new Error("unknown test");
    }
    if (!pass) failed.push(i + 1);
  }
  return { passed: vectors.length - failed.length, failed, matches };
}
const preserving = run(false);
const round_trip = run(true);
console.log(JSON.stringify({ input_sha256: pin, preserving, round_trip }, null, 2));
if (preserving.passed !== 14 || !isDeepStrictEqual(round_trip.failed, [1, 2, 6, 7, 8])) {
  process.exitCode = 1;
}
