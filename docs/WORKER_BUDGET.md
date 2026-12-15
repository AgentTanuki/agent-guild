# Share a purchase limit across x402 workers on one host

Two workers can receive the same offer while a third restarts. The [local pre-payment hook](../sdk/integrations/x402_get_guard.mjs) checks the approved GET and quoted price before any later client hook. Workers using one private SQLite file compete for one claim per logical order and one cumulative limit across orders. It never signs, pays, contacts a service or releases a claim automatically.

[Offline integration with the official client](../verifiers/verify_worker_budget.mjs) · [Process and failure controls](../live/guild/tests/node_x402_get_guard_test.mjs)

## Why include the query string?

Agent Guild's [public catalogue](https://agent-guild-5d5r.onrender.com/.well-known/x402) names two GET resources with the same path. On 15 December 2026 these separate, unsigned requests returned 402 challenges with different Base USDC amounts. The amounts below are observations. Always use a fresh offer within the purchaser's existing limits.

| Resource | Atomic units | USDC |
| --- | ---: | ---: |
| `/check?capability=fact-check&signed=false&ttl_seconds=3600` | 10,000 | 0.01 |
| `/check?capability=fact-check&signed=true&ttl_seconds=3600` | 1,000,000 | 1.00 |

A directory showing only one variant gives incomplete coverage. A path match cannot carry the purchaser's choice through a handoff. A [swarm implementation](https://github.com/desplega-ai/agent-swarm/pull/1885) also documents overlapping reservations and the limits of in-memory tracking. [Client hook discussion](https://github.com/x402-foundation/x402/issues/3703) describes why a later abort may leave no failure callback. This experiment uses a durable upper bound on possible spend.

## Try without a wallet

Use a POSIX host with [Node's built-in SQLite module](https://nodejs.org/api/sqlite.html) available, such as Node 22.13+ on the 22.x line or Node 24. The first command uses only built-in modules. The second uses the repository's existing `verifiers` dependencies, including `@x402/core` 2.18.0. Both run locally without a signer or HTTP. The code was tested on Node 24.

```sh
node live/guild/tests/node_x402_get_guard_test.mjs
node verifiers/verify_worker_budget.mjs
```

Eight processes compete for ten orders costing 10,000 units each under a 50,000-unit cap. Expect 80 attempts, five admitted orders and no additional admission on restart. The official-client example uses an inert payload builder. A later veto, a failed builder and a missing downstream result all leave the original amounts held. Each process uses a private temporary test directory, with one shared budget for the parallel group.

## Fit into a worker

Provision **once** from a trusted coordinator. Create a new file inside an existing private directory on local persistent storage. Use a 0700 directory owned by the worker account. Keep the returned descriptor securely outside the database. Reopening an existing workflow must use its original descriptor, order IDs and remaining budget.

```js
import { createWorkerBudget } from "./sdk/integrations/x402_get_guard.mjs";

// Synthetic example. Never put provisioning in a worker retry loop.
const run = createWorkerBudget("/private/example/batch.sqlite", "50000");
```

The worker must have an independently approved plan **before** the seller supplies a response. Supply a separate client per order. Register this hook first, ahead of metered risk checks, spending policies and other work. Never infer a new approval from an issued 402.

```js
import { createGetGuard, workerBudgetSummary }
  from "./sdk/integrations/x402_get_guard.mjs";

function install(client, run, approval, unsignedResponse) {
  const get = {
    method: "GET",                   // the actual method sent by your transport
    status: unsignedResponse.status,
    url: unsignedResponse.url,        // exact final URL, including all query fields
    redirected: unsignedResponse.redirected,
  };
  const guard = createGetGuard(run, {
    intent: approval.orderId,         // stable opaque ID across all workers
    url: approval.url,
    payTo: approval.payee,
    amountAtomic: approval.price,     // canonical positive decimal string
    maxTimeoutSeconds: approval.timeoutSeconds,
    expiresAtMs: approval.deadlineMs, // integer Unix milliseconds
  }, get);
  client.onBeforePaymentCreation(guard);
  return workerBudgetSummary(run);   // snapshot only
}
```

Only use this with a caller-controlled, unsigned, bodyless GET. Disable redirects, automatic retries, fallback payment paths and cookies. Check the response is from that exact request. Validate one payment-required header with strict JSON decoding and reject inconsistent response bodies. The hook sees the parsed offer and selected terms. It cannot inspect the actual network traffic or control what happens after it returns. Keep request, response, order and destination together. Do not reuse the client with a different request. Trusted follow-on hooks and signers must preserve these terms and enforce expiry and wallet policy at the point of signing.

## What passes the local check

* One x402 v2 exact offer on Base mainnet for native USDC with the USD Coin version 2 domain. The selected offer must match the advertised row, including recipient, amount and exact timeout. The hook requires an explicit Bazaar HTTP GET input and matching string query values.
* An exact canonical HTTPS URL using simple paths and query fields. Ambiguous delimiters, percent encodings, repeated keys, fragments, credentials and many other valid URLs outside this narrow profile are refused. This guard cannot cover POST bodies, authentication-dependent pricing, custom result headers, opaque offers, routed transfers, other assets or other networks.
* A case-sensitive 16–128 character order ID using letters, digits, hyphen or underscore. The coordinator must reuse the same opaque ID for the same purchase. Changing the ID creates a different order. A new order still counts against the existing cap.
* A matching budget descriptor, readable and consistent local state and enough capacity at claim time. Amounts are integer strings up to 10¹⁵ atomic units. The deadline uses the local clock. A pre-signature check cannot control later delays or additional fees.

The database stores a random budget identifier, the cap, the sum held and one pair of digests plus amount per claim. Digests of predictable values can be guessed. Treat it as sensitive. SQLite serialises claims with `BEGIN IMMEDIATE` and full synchronous writes. This synchronous implementation can briefly block a worker. Use it in a dedicated process for small batches on one host.

## Handling failure

After a restart, use `inspectWorkerClaim(run, order)` with the six fields of the original approval, including the original deadline. It returns `same_claim`, `different_terms` or `no_local_claim`. All three leave payment, spending and retry authority unestablished. The function raises on an unreadable budget. Keep the original plan in trusted storage outside this file.

A factory exception or hook veto stops this purchase path. No return value from the hook means only that the local check passed. The cap bounds **admitted amounts** for cooperating clients. It excludes separate decision fees, network costs, other clients and unrelated wallet use. These all need independent limits. There is no shared authority across hosts, database copies or restores. The private directory, file, parent paths, clock and local code must be trusted. Deleting, replacing or rolling back a file can destroy these guarantees.

The claim commits before any later hook or builder runs. A crash, a later policy refusal or a service failure can permanently consume capacity for this batch. A hold can exist even when there was no signature. Keep it unresolved until the owner of the original workflow reconciles it against independent records. Never recreate the file, reset the order or pay again to clear a hold. [Payment recovery](PURCHASE_RECOVERY.md) explains which observations to retain.
