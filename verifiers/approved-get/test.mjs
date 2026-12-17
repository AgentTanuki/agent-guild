import assert from "node:assert/strict";
import { test } from "node:test";
import { createApprovedGetHook as guard } from "../../sdk/agentguild_approved_get.mjs";
import { approval, makeRequest, at, context, exampleQuote, option } from "./fixture.mjs";

function trial() {
  const state = { approval: approval(), request: makeRequest(), ctx: context(), now: at,
    lookups: 0, reviews: 0, visited: [] };
  const opts = {
    request: state.request,
    now: () => state.now,
    readApproval: async key => {
      state.lookups++;
      state.visited.push(key);
      return state.approval;
    },
    policy: async () => { state.reviews++; },
  };
  return { state, opts };
}
const holds = value => {
  assert.equal(value?.abort, true);
  assert.equal(typeof value.reason, "string");
  assert.doesNotMatch(value.reason, /sensitive|seller\.example|job-[ab]|provider-[ab]/);
};

test("one GET checks current approval around a single policy review", async () => {
  const { state: s, opts } = trial();
  let seen;
  opts.policy = async ctx => { seen = ctx; s.reviews++; };
  const hook = guard(opts);
  assert.equal(await hook(s.ctx), undefined);
  assert.deepEqual(s.visited, ["job-a", "job-a"]);
  assert.deepEqual(seen, s.ctx);
  assert.notEqual(seen, s.ctx);
  assert.doesNotMatch(JSON.stringify(seen), /job-a|provider-a|approved/);
  holds(await hook(s.ctx));
  assert.equal(s.reviews, 1);
});

for (const [label, edit] of Object.entries({
  "unexpected merchant": s => { s.approval.request.merchantId = "provider-b"; },
  "same merchant, wrong order": s => { s.approval.request.orderId = "job-b"; },
  "changed approved resource": s => { s.approval.request.url += "x"; },
  "new task for same price": s => { s.ctx = context(exampleQuote(makeRequest("job-a", "other").url)); },
  "wrong transport method": s => { s.approval.request.method = "POST"; },
  "missing approval": s => { s.approval = null; },
  "refused approval": s => { s.approval.state = "held"; },
  "unknown revision": s => { delete s.approval.revision; },
  "unrecognised approval constraint": s => { s.approval.currency = "EUR"; },
  "changed amount": s => { s.ctx.selectedRequirements.amount = "10001"; },
  "lower price is also different": s => { s.ctx.selectedRequirements.amount = "9999"; },
  "different recipient": s => { s.ctx.selectedRequirements.payTo = "0x" + "34".repeat(20); },
  "different asset": s => { s.ctx.selectedRequirements.asset = s.ctx.selectedRequirements.payTo; },
  "different timeout": s => { s.ctx.selectedRequirements.maxTimeoutSeconds = 301; },
  "different extra fields": s => { s.ctx.selectedRequirements.extra.version = "1"; },
  "deadline reached": s => { s.now = s.approval.expiresAtMs; },
  "expiry in seconds": s => { s.approval.expiresAtMs = Math.trunc(at / 1000); },
  "unknown clock": s => { s.now = NaN; },
  "approval changed after pin": s => { s.request.orderId = s.approval.request.orderId = "job-b"; },
  "moved URL and approval after pin": s => {
    s.request.url = s.approval.request.url = makeRequest("job-a", "new").url;
    s.ctx = context(exampleQuote(s.request.url));
  },
})) {
  test(label + " stops before any policy expense", async () => {
    const { state: s, opts } = trial();
    const hook = guard(opts);
    edit(s);
    holds(await hook(s.ctx));
    assert.equal(s.reviews, 0);
  });
}

for (const [label, edit] of Object.entries({
  "missing selected quote": c => { delete c.selectedRequirements; },
  "duplicate selected option": c => { c.paymentRequired.accepts.push(option()); },
  "selection outside the offered list": c => { c.paymentRequired.accepts = []; },
  "v1": c => { c.paymentRequired.x402Version = 1; },
  "marked discovery": c => { c.paymentRequired.extensions["agent-guild-discovery"] = null; },
  "discovery error": c => { c.paymentRequired.error = " discovery_only: skip"; },
  "non-executable": c => { c.paymentRequired.executable = false; },
  "non-executable details": c => { c.paymentRequired.detail = { executable: false }; },
  "ill-typed discovery flag": c => { c.paymentRequired.discovery_only = "true"; },
  "absent input description": c => { delete c.paymentRequired.extensions; },
  "HEAD": c => { c.paymentRequired.extensions.bazaar.info.input.method = "HEAD"; },
  "body": c => { c.paymentRequired.extensions.bazaar.info.input.body = {}; },
  "required input absent": c => {
    c.paymentRequired.extensions.bazaar.schema.properties.input.properties.queryParams.required.push("size");
  },
  "different query": c => { c.paymentRequired.extensions.bazaar.info.input.queryParams.name = "other"; },
  "malformed required fields": c => {
    c.paymentRequired.extensions.bazaar.schema.properties.input.properties.queryParams.required = false;
  },
})) {
  test(label + " never asks for a private record", async () => {
    const { state: s, opts } = trial();
    edit(s.ctx);
    holds(await guard(opts)(s.ctx));
    assert.deepEqual([s.lookups, s.reviews], [0, 0]);
  });
}

for (const [name, override] of Object.entries({
  "ambiguous amount": { amount: "01" }, "numeric amount": { amount: 10000 },
  "zero amount": { amount: "0" }, "too large": { amount: (2n ** 256n).toString() },
  "wrong chain": { network: "eip155:1" }, "unbounded": { scheme: "upto" },
  "other asset": { asset: option().payTo }, "zero recipient": { payTo: "0x" + "0".repeat(40) },
  "negative timeout": { maxTimeoutSeconds: -1 }, "ambiguous extra": { extra: null },
  "unknown option field": { fee: 1 },
})) {
  test("rejects " + name + " even if both agree", async () => {
    const { state: s, opts } = trial();
    Object.assign(s.ctx.selectedRequirements, override);
    Object.assign(s.approval.requirements, override);
    holds(await guard(opts)(s.ctx));
    assert.equal(s.reviews, 0);
  });
}

test("same amount, different options require full agreement", async () => {
  const { state: s, opts } = trial();
  const second = { ...option(), maxTimeoutSeconds: 120 };
  s.ctx.paymentRequired.accepts.push(second);
  s.ctx.selectedRequirements = second;
  holds(await guard(opts)(s.ctx));
  assert.equal(s.reviews, 0);
  s.approval.requirements = structuredClone(second);
  assert.equal(await guard(opts)(s.ctx), undefined);
  assert.equal(s.reviews, 1);
});

test("missing policy, approval reader or unusable GET fails construction", () => {
  const { opts } = trial();
  for (const [key, bad] of [["policy", null], ["readApproval", null], ["now", 0]]) {
    assert.throws(() => guard({ ...opts, [key]: bad }));
  }
  for (const override of [
    { orderId: "" }, { merchantId: "x y" }, { method: "HEAD" }, { method: "POST" },
    { body: "" }, { url: "https://a:b@seller.example/" }, { url: "http://seller.example/" },
    { url: makeRequest().url + "#" }, { url: makeRequest().url + "%x" }, { url: "/url" },
  ]) {
    assert.throws(() => guard({ ...opts, request: { ...makeRequest(), ...override } }));
  }
});

test("repeated URL parameter names stay unresolved", async () => {
  const { state: s, opts } = trial();
  s.request.url += "&name=summary";
  s.approval.request.url = s.request.url;
  s.ctx = context(exampleQuote(s.request.url));
  holds(await guard(opts)(s.ctx));
  assert.equal(s.reviews, 0);
});

test("eight concurrent workers sharing this hook reach policy only once", async () => {
  const { state: s, opts } = trial();
  const hook = guard(opts);
  const results = await Promise.all(Array.from({ length: 8 }, () => hook(s.ctx)));
  assert.equal(results.filter(x => x === undefined).length, 1);
  assert.equal(results.filter(x => x?.abort).length, 7);
  assert.deepEqual([s.lookups, s.reviews], [2, 1]);
});

for (const [name, change] of Object.entries({
  "actor revoked approval": s => { s.approval.state = "revoked"; },
  "approval was withdrawn and reinstated": s => { s.approval.revision = "v3"; },
  "clock moved backward": s => { s.now--; },
  "approval expired": s => { s.now = s.approval.expiresAtMs; },
  "approved amount changed": s => { s.approval.requirements.amount = "10001"; },
  "new deadline": s => { s.approval.expiresAtMs += 1000; },
  "actual request changed": s => { s.request.url += "2"; },
  "context changed": s => { s.ctx.selectedRequirements.amount = "2"; },
  "policy changed its copy": (_, copy) => { copy.selectedRequirements.extra.name = "other"; },
  "policy failed": () => { throw Error("sensitive"); },
  "unexpected policy result": () => true,
  "normal policy rejection": () => ({ abort: true, reason: "sensitive" }),
})) {
  test("no release after review if " + name, async () => {
    const { state: s, opts } = trial();
    opts.policy = async copy => { s.reviews++; return change(s, copy); };
    const hook = guard(opts);
    holds(await hook(s.ctx));
    holds(await hook(s.ctx));
    assert.equal(s.reviews, 1);
  });
}

test("approval lookup failure consumes its attempt without exposing the error", async () => {
  for (const failAt of [1, 2]) {
    const { state: s, opts } = trial();
    opts.readApproval = async () => {
      if (++s.lookups === failAt) throw Error("sensitive");
      return s.approval;
    };
    const hook = guard(opts);
    holds(await hook(s.ctx));
    holds(await hook(s.ctx));
    assert.equal(s.reviews, failAt - 1);
  }
});
