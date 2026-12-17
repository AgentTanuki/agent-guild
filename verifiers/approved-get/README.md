# Check the order before paying for a review

An agent approves one GET for 10,000 atomic USDC units. A second service at the same merchant costs exactly as much. A spending cap admits either. This optional local check asks for the original order before a separate policy can incur a fee. It also checks the approval again when the policy returns.

[Machine entry](service.json) · [Example](example.mjs) · [Hook](../../sdk/agentguild_approved_get.mjs) · [Local journal](../../sdk/agentguild_review_once.mjs)

## Try it without credentials or network access

These commands assume the repository root and Node 24. The example uses a fixed clock and no signer. The process tests create and remove a temporary private journal on a POSIX host.

```sh
node verifiers/approved-get/example.mjs
node --test verifiers/approved-get/test.mjs verifiers/approved-get/process.mjs
```

Only the unchanged order reaches the simulated reviewer. A different merchant, job or service holds even at the same price. All second uses of a hook hold. The price and approval in the example are fictional.

With the dependencies pinned in [verifiers/package-lock.json](../package-lock.json) already installed, run the two integration tests below. They exercise the official x402 client with an empty counter in place of any signing scheme, and the existing Guild policy with a temporary test issuer and simulated transport.

```sh
node --test verifiers/approved-get/client.mjs verifiers/approved-get/policy.mjs
```

## Inputs from the purchasing application

1. Pin the actual HTTPS GET from a trusted request builder. Keep the exact URL, method, merchant and order. Restrict this profile to public, bodyless GETs with no redirects or hidden merchant, authentication or order state. Exclude secrets from URLs. Use a unique stable local order ID for each intended purchase. Retain that ID across workers and restarts, even if the checkout terms change.
2. Resolve the merchant independently. Bind its identity to the request destination and payment recipient. Verify the offer and its validity window separately. Confirm the order with the buyer's own policy. Keep the approval in an authenticated local store. A service, quote, matching account or agent message cannot grant spending authority.
3. Save the full approved x402 requirements, including extra fields and timeout. Bound the approval by the earliest relevant expiry. Use UTC epoch milliseconds with an exclusive deadline. Reissue a unique revision for every state change, including reversal. Make the reader return the current record or no approval. Never assemble a grant by copying an incoming 402.

The [fixture](fixture.mjs) gives the exact record shapes. The hook accepts only `state: "approved"`, a revision string, the pinned request, full requirements and `expiresAtMs`. Both identifiers and the revision use 1–128 ASCII letters, digits or `_.:-` with an alphanumeric first character. The terms must describe one exact Base USDC option in the offered list. Query fields must agree with the concrete HTTP Bazaar input and satisfy the advertised required names. Repeated names, incomplete examples, discovery quotes and HEAD requests hold. This narrow check does not implement general JSON Schema validation.

## Share a review slot across workers

Provision one local SQLite journal using `createReviewJournal(absolutePath)` **once** on a trusted, durable POSIX host. Pin the returned identity separately. The real absolute path must lie in a private directory owned by the worker account. Every worker uses that same path and identity. A wrong ID, absent journal, nonprivate permissions or failed commit stops the attempt. The journal stores an identity and hashes of order IDs. It contains no payment proof.

The following wiring assumes your application has already set up an isolated x402 client and a trusted policy. The test doubles in the example only count calls.

```js
import { createApprovedGetHook } from "./sdk/agentguild_approved_get.mjs";
import { reviewReservation } from "./sdk/agentguild_review_once.mjs";

client.onBeforePaymentCreation(createApprovedGetHook({
  request: pinnedGet,
  readApproval: orderId => buyerStore.current(orderId),
  reserveReview: reviewReservation(absolutePath, pinnedJournalId),
  policy: existingPaymentPolicy,
}));
```

Use a dedicated client per order. Install this wrapper once, before any paid hook or other side effect. Pass the downstream policy inside the wrapper. Registering it separately can charge twice. A policy can be the [existing x402 payment policy](../../sdk/integrations/x402_payment_policy.mjs) with its own independently limited decision transport. Only its documented success result, `undefined`, permits the final local checks. A denial or exception holds. The wrapper forwards the x402 context alone. The local order and approval stay with the caller.

For a single hook in one process, omitting `reserveReview` gives one use of that hook only. Multiple clients need one shared durable reservation. A [SQLite write transaction](https://www.sqlite.org/lang_transaction.html) commits before the policy starts. Never create another journal after a crash, restore a stale backup, use multiple replicas, or split this file across hosts. A distributed buyer needs its own strongly consistent, durable claim for the same stable order ID and a trustworthy source of current approval.

## Failure and recovery

* A mismatched quote consumes the hook but leaves a shared slot untouched. A successful reservation consumes the slot permanently. No lease releases it. A crash or denial after reservation can leave no completed work. Resolve that state against authoritative records.
* If the approval expires or changes during the downstream check, the outer purchase holds. A separate review fee could already have been incurred. This guard cannot recover that fee or attest to delivery.
* The official client exposes the offer and selected option to the hook. The application must still bind the actual HTTP operation, control subsequent client code and recheck approval at the signing and dispatch boundaries. The guard cannot detect a changed order behind identical inputs, cancel a previously issued authorization, or enforce a deadline on chain. Treat all input as parsed plain data. The caller owns the trusted clock, signer, grant storage, transport and limits.
* An allowed hook proves neither payment nor permission to retry. For missing responses, retain a separate [purchase journal](../../sdk/agentguild_purchase.py) and [reconcile the existing attempt](../../docs/PURCHASE_RECOVERY.md) before any new authorization.

The local checks issue no network request, transfer or bill. [You and colleagues](https://arxiv.org/abs/2612.05226) motivated the same-price substitution test. This example uses invented orders and a deterministic comparison.
