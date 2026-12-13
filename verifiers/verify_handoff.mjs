// Offline reader for the public synthetic example. No AG SDK, network or payment.
// This checks the specified bytes and relationships, never an execution claim.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { resolve } from "node:path";

function hash(text) {
  assert.equal(typeof text, "string");
  return createHash("sha256").update(text, "utf8").digest("hex");
}

function receipt(kind, ...values) {
  return hash(["agent-guild/handoff-" + kind + "/v1", ...values].join("\n"));
}

function checkInput(record, period) {
  assert.equal(record.caller_utf8, "test-buyer");
  assert.equal(record.operation_key_utf8, "test-operation");
  assert.deepEqual(record.fields, { method: "report", period });
  const body = record.fields.method + ":" + record.fields.period;
  assert.equal(record.request_utf8, body);
  return hash(body);
}

export function checkHandoffExample(document) {
  if (Object.hasOwn(document, "trace")) {
    assert.equal(document.contract, "agent-guild/handoff-example/v1");
    assert.equal(document.synthetic, true);
    assert.equal(document.authorizes_payment, false);
    assert.equal(document.authorizes_replay, false);
    assert.equal(document.cost_credits, 0);
  }
  const t = document.trace ?? document;
  assert.equal(t.synthetic, true);
  const a = t.inputs.admitted;
  const b = t.inputs.changed_request;
  const original = checkInput(a, "daily");
  const presented = checkInput(b, "weekly");
  assert.notEqual(original, presented);
  assert.equal(t.original, a.request_utf8);
  assert.equal(t.changed, b.request_utf8);
  assert.deepEqual(t.verification.changed_fields, ["period"]);
  assert.deepEqual(t.inputs.after_lost_reply, a);
  const task = t.admitted.task_id;
  assert.equal(task, "657f365e14d0fd1cf826d10596250566");
  const binding = receipt("binding", hash(a.caller_utf8), hash(a.operation_key_utf8), task, original);
  const common = { task_id: task, bound_sha256: original, binding_receipt_id: binding };
  assert.deepEqual(t.admitted, { ...common, state: "queued" });
  assert.deepEqual(t.before_finish, { ...common, state: "started_outcome_unknown" });
  const conflict = receipt("conflict", binding, presented);
  assert.deepEqual(t.changed_request, {
    ...common, state: "request_conflict", presented_sha256: presented, conflict_id: conflict,
  });
  assert.equal(t.recovered_bytes_utf8, "sample-output");
  const result = hash(t.recovered_bytes_utf8);
  const stored = receipt("result", binding, result);
  assert.deepEqual(t.after_lost_reply, {
    ...common, state: "stored", result_sha256: result, result_receipt_id: stored,
  });
  assert.deepEqual(t.controls.same_request, t.after_lost_reply);
  for (const other of [t.controls.other_caller, t.controls.other_key, t.before_late_arrival]) {
    assert.deepEqual(other, { state: "unknown" });
  }
  assert.deepEqual(t.second_order_same_event, { state: "event_conflict" });
  assert.deepEqual(t.explicit_close, { state: "closed_before_admission" });
  assert.deepEqual(t.late_arrival, t.explicit_close);
  return {
    synthetic: true, internally_consistent: true, changed_field: "period",
    binding_receipt_id: binding, conflict_id: conflict, result_receipt_id: stored,
    event_reuse_checked: false, execution_verified: false, delivery_verified: false, settlement_verified: false,
  };
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const path = process.argv[2] ?? new URL("../live/guild/app/artifacts/handoff-example.json", import.meta.url);
  const bytes = readFileSync(path);
  assert(bytes.length <= 32 * 1024, "expected the public synthetic fixture only");
  console.log(JSON.stringify(checkHandoffExample(JSON.parse(bytes.toString("utf8")))));
}
