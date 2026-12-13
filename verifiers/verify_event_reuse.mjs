// Independent, offline checker for the fixed AG transfer-reuse example.
// A consistent comparison does not prove a historical refusal or a transfer.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { checkHandoffExample } from "./verify_handoff.mjs";

const frozen = "4a39aa9cf95fd891a1b5744493d24949cb1deccccca03e53c8644042e0b2dc18";

function hash(bytes) {
  return createHash("sha256").update(bytes).digest("hex");
}

function id(tag, ...args) {
  return hash(["agent-guild/handoff-" + tag + "/v1", ...args].join("\n"));
}

function uint(value) {
  assert(Number.isSafeInteger(value) && value >= 0);
  return Buffer.from(value.toString(16).padStart(64, "0"), "hex");
}

function coordinate(event) {
  assert.match(event.transaction_hex, /^[0-9a-f]{64}$/);
  assert(event.chain_id > 0);
  return hash(Buffer.concat([
    uint(event.chain_id), Buffer.from(event.transaction_hex, "hex"), uint(event.log_index),
  ]));
}

export function checkEventExample(doc, priorBytes) {
  assert(Buffer.isBuffer(priorBytes));
  assert.equal(hash(priorBytes), frozen);
  assert.equal(doc.example_sha256, frozen);
  const prior = JSON.parse(priorBytes.toString("utf8"));
  const binding = checkHandoffExample(prior).binding_receipt_id;
  assert.equal(doc.contract, "agent-guild/handoff-event-check/v1");
  assert.equal(doc.synthetic, true);
  assert.equal(doc.cost_credits, 0);
  assert.equal(doc.authorizes_payment, false);
  assert.equal(doc.authorizes_replay, false);
  const expected = { chain_id: 8453, transaction_hex: "11".repeat(32), log_index: 0 };
  const base = prior.trace.inputs.admitted;
  assert.deepEqual(doc.first, { ...base, event: expected, admission: prior.trace.admitted });
  assert.deepEqual(doc.second, { ...base, event: expected, operation_key_utf8: "second-order" });
  assert.equal(doc.first.caller_utf8, doc.second.caller_utf8);
  assert.notEqual(doc.first.operation_key_utf8, doc.second.operation_key_utf8);
  assert.deepEqual(doc.control, {
    changed_event: { ...expected, log_index: 1 }, same_allocation: false, decision: "hold_inconclusive",
  });
  const allocate = event => id("allocation", binding, coordinate(event));
  const allocation = allocate(doc.first.event);
  assert.equal(allocation, doc.allocation_id);
  assert.equal(allocate(doc.second.event), allocation);
  assert.notEqual(allocate(doc.control.changed_event), allocation);
  const second = doc.second;
  const comparison = id("event-reuse", allocation, hash(second.caller_utf8),
                        hash(second.operation_key_utf8), hash(second.request_utf8));
  assert.deepEqual(doc.comparison, { decision: "hold_event_reuse", comparison_id: comparison });
  assert.deepEqual(doc.verification.allocation_id,
    ["agent-guild/handoff-allocation/v1", "binding_receipt_id", "event"]);
  assert.deepEqual(doc.verification.comparison_id, ["agent-guild/handoff-event-reuse/v1",
    "allocation_id", "H(second.caller_utf8)", "H(second.operation_key_utf8)", "H(second.request_utf8)"]);
  assert.deepEqual(doc.observed_in_rehearsal, {
    response: prior.trace.second_order_same_event, second_lookup: { state: "unknown" },
  });
  return {
    synthetic: true, example_sha256: frozen, allocation_id: allocation, comparison_id: comparison,
    same_allocation: true, changed_log_matches: false, refusal_verified: false,
    execution_verified: false, delivery_verified: false, settlement_verified: false,
  };
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const example = new URL("../live/guild/app/artifacts/handoff-event.json", import.meta.url);
  const archive = new URL("./handoff/" + frozen + ".json", import.meta.url);
  const event = readFileSync(process.argv[2] ?? example);
  const saved = readFileSync(process.argv[3] ?? archive);
  assert(event.length <= 16384 && saved.length === 6097);
  console.log(JSON.stringify(checkEventExample(JSON.parse(event.toString("utf8")), saved)));
}
