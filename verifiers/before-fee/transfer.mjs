// Fictional worker records. No account, transaction submission, signer or network.
import { readFileSync } from "node:fs";
import assert from "node:assert/strict";
import { createBaseUsdcTransferReview, compareTransferReviews as compare }
  from "../../sdk/integrations/x402_transfer_review.mjs";

const pair = JSON.parse(readFileSync(new URL("./pair.json", import.meta.url), "utf8"));
const q = pair.expectedPayment;
const payer = "0x" + "33".repeat(20);
const nonce = "0x" + "44".repeat(32);
const expiresAt = 1100;
const options = {payer, expiresAt, expectedPayment: structuredClone(q), allocation: "a".repeat(64)};
const blue = createBaseUsdcTransferReview(options);
const next = {...options, allocation: "b".repeat(64),
  expectedPayment: {...q, resource: pair.offers[1].url}};
const green = createBaseUsdcTransferReview(next);
const request = {allocation: options.allocation, method: "GET", url: q.resource, status: 402, redirected: false};
const other = {...request, allocation: next.allocation, url: next.expectedPayment.resource};
const typedData = {
  domain: {name: "USD Coin", version: "2", chainId: 8453, verifyingContract: q.asset},
  types: {TransferWithAuthorization: [
    {name: "from", type: "address"}, {name: "to", type: "address"},
    {name: "value", type: "uint256"}, {name: "validAfter", type: "uint256"},
    {name: "validBefore", type: "uint256"}, {name: "nonce", type: "bytes32"},
  ]},
  primaryType: "TransferWithAuthorization",
  message: {from: payer, to: q.payTo, value: BigInt(q.amount), validAfter: 0n, validBefore: 1100n, nonce},
};
const original = {now: 1000, request, typedData};
const edit = m => ({...typedData, message: {...typedData.message, ...m}});
const changed = edit({nonce: "0x" + "77".repeat(32)});
const first = blue(original);
assert.equal(first.state, "fields_match");
assert.ok(Object.isFrozen(first));
options.expectedPayment.amount = "1"; // policy already copied it
assert.deepEqual(first, blue(original));
assert.deepEqual(first, blue({...original, now: 1099}));
assert.deepEqual(first, blue({...original, now: 980}));
assert.deepEqual(first, blue({...original, typedData: {...typedData, domain:
  {...typedData.domain, verifyingContract: "0x" + q.asset.slice(2).toUpperCase()}}}));
const mismatches = {};
function blocked(patch, reason) {
  const result = blue({...original, ...patch});
  assert.deepEqual(result, {state: "hold", reason, authorizes_payment: false, authorizes_retry: false});
  mismatches[reason] = (mismatches[reason] || 0) + 1;
}
for (const now of [0, -1, 2.2, "1000", NaN, Infinity, Number.MAX_SAFE_INTEGER + 1])
  blocked({now}, "input");
for (const d of [other, {url: other.url}, {allocation: other.allocation}, {method: "POST"}, {method: "HEAD"},
         {status: 200}, {status: "402"}, {redirected: true}, {body:""},
         {url: q.resource.replace("part=1&part=2", "part=2&part=1")}])
  blocked({request: {...request, ...d}}, "request");
for (const d of [{chainId: 1}, {chainId: "8453"}, {name: "USD"}, {version: 2},
         {verifyingContract: payer}, {extra: true}])
  blocked({typedData: {...typedData, domain: {...typedData.domain, ...d}}}, "domain");
for (const d of [{from: q.payTo}, {to: payer}, {to: [q.payTo]}, {value: 4999n},
         {value: 5001n}, {value: "5000"}, {value: 5000}, {extra: 1}])
  blocked({typedData: edit(d)}, "transfer");
for (const bad of [1, null, ["0x" + "12".repeat(32)], "11".repeat(32), "0x00", nonce+"11"])
  blocked({typedData: edit({nonce: bad})}, "nonce");
for (const d of [{validAfter: 1n}, {validBefore: 1000n}, {validBefore: 999n},
         {validBefore: 1101n}, {validBefore: 1099}, {validAfter: "0"}])
  blocked({typedData: edit(d)}, "time");
blocked({now: 979}, "time");
blocked({now: 1100}, "time");
for (const patch of [{primaryType: "ReceiveWithAuthorization"}, {types: {}}, {unexpected: 1}])
  blocked({typedData: {...typedData, ...patch}}, "layout");
const swapped = structuredClone(typedData);
swapped.types.TransferWithAuthorization.reverse();
blocked({typedData: swapped}, "layout");
const accessor = {...typedData.message};
Object.defineProperty(accessor, "to", {get() {throw Error("should not run");}});
blocked({typedData: {...typedData, message:accessor}}, "transfer");

const trusted = {...options, expectedPayment: q};
for (const bad of [{payer: null}, {allocation: 42}, {expiresAt: 0}, {expiresAt: 1.2}, {extra: true}])
  assert.throws(() => createBaseUsdcTransferReview({...trusted, ...bad}));
for (const patch of [{network: "eip155:1"}, {asset: payer}, {payTo: "0x" + "00".repeat(20)}, {amount: "00"},
        {amount: 5000}, {maxTimeoutSeconds: -1}, {scheme: "upto"}, {resource:"http://seller.example/"},
        {resource: q.resource+"#"}, {resource:"https://alias@seller.example/x"}, {resource:"https://x.example/./r"}])
  assert.throws(() => createBaseUsdcTransferReview({...trusted, expectedPayment: {...q, ...patch}}));

const samePaymentDifferentJob = green({...original, request: other});
const separate = green({...original, request: other, typedData: changed});
const repeatWithNewNonce = blue({...original, typedData: changed});
const differentTimeSameNonce = blue({...original, typedData: edit({validBefore: 1080n})});
const reallocated = createBaseUsdcTransferReview({...next, allocation: request.allocation})(
    {...original, request:{...other, allocation: request.allocation}, typedData:changed});
const cases = {
  same_observation: [first, first],
  new_authorization_same_order: [first, repeatWithNewNonce],
  same_authorization_two_orders: [first, samePaymentDifferentJob],
  separate_orders: [first, separate],
  same_authorization_changed_expiry: [first, differentTimeSameNonce],
  same_allocation_new_terms: [first, reallocated],
};
const want = [[], ["multiple_authorizations"], ["authorization_reused"], [], ["transfer_changed"], ["allocation_changed"]];
const results = {};
let index = 0;
for (const [name, rows] of Object.entries(cases)) {
  const result = compare(rows);
  assert.deepEqual(result.conflicts, want[index++]);
  assert.equal(result.state, result.conflicts.length ? "hold" : "observed");
  assert.equal(result.repeats, name === "same_observation" ? 1 : 0);
  assert.deepEqual(result, compare([...rows].reverse()));
  assert.equal(result.authorizes_payment, false);
  assert.equal(result.authorizes_retry, false);
  results[name] = result;
}
assert.deepEqual(compare(Object.values(cases).flat()).conflicts, want.flat().sort());
assert.equal(compare(Array(256).fill(first)).repeats, 255);
for (const rows of [[], Array(257).fill(first), [first, {}], [null], [{...first, authorizes_retry:true}]])
  assert.equal(compare(rows).state, "hold");
assert.equal(first.authorization, samePaymentDifferentJob.authorization);
assert.equal(first.transfer, samePaymentDifferentJob.transfer);
assert.notEqual(first.order, samePaymentDifferentJob.order);
for (const secret of [nonce, payer, q.resource, q.payTo]) assert.ok(!JSON.stringify(first).includes(secret));
console.log(JSON.stringify({synthetic:true, mismatches, results}));
