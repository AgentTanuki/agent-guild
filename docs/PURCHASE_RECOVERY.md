# x402 payment recovery

**After a timeout, hold fresh signatures for that order.** Preserve the request and original payment in your private vault. Keep automatic payment and redirects disabled during recovery. An identical replay can still settle the original charge if the first attempt failed to reach the seller.

| Stage | Free tool | What it does |
| --- | --- | --- |
| Before a worker signs | [Local purchase journal](../sdk/agentguild_purchase.py) | Claims one order before invoking your payment constructor |
| Missing response | [Recovery MCP server](https://agent-guild-5d5r.onrender.com/mcp/payment-recovery/) or `POST /payment-recovery/reconcile` | Compares redacted observations for up to 32 attempts |
| Lost task ID | [Receiver journal and synthetic controls](HANDOFF_RECOVERY.md) | Lets cooperating sellers retain a job under an authenticated caller and stable operation key |
| Seller says refunded | [Refund checks](REFUNDS.md) | Separates account credit from a wallet transfer and compares Base USDC returns locally |
| Unknown Base USDC nonce or missing transaction hash | [Local nonce and transfer checks](LOCAL_RECOVERY.md) | Compares EIP-3009 state or finds a matching transfer or cancellation via your trusted RPC |
| Missing AG signed list | [Watchlist recovery](WATCHLIST.md) | Describes replay at the original product URL |

## Compare attempts

For a reported remedy, set `refund_state` to `reported`, `account_credit`,
`unused_balance`, `wallet_pending` or `wallet_transfer`. Keep the original
settlement and delivery fields. A return never replaces the original
`transfer` number. On `hold_and_check_refund`, keep new payments, replays and
lookups on hold for that order. See [local checks](REFUNDS.md).

Use the [tool schemas](https://agent-guild-5d5r.onrender.com/.well-known/mcp/payment-recovery-server-card.json). Send only **temporary integers, booleans and the listed categories**. Do not send real order IDs, URLs, transaction hashes, wallet addresses, nonces, signatures, headers or personal data. The service sees the pattern of the batch and normal network metadata. No identity, key or payment is needed.

Give each distinct purchase, set of terms, authorization and confirmed transfer a number from 1 to 32 within its own column. Restart numbering for each batch. Keep all attempts for one purchase together. The terms include method, full destination, result-affecting headers, body, payment account, network, token, amount and recipient. A confirmed transfer means one independently checked transfer event, including its chain and log index. Two reports of the same transfer share a number. Omit `transfer` unless confirmed. A consumed nonce alone can also mean cancellation.

Send this example as arguments to `guild_x402_reconcile` or as JSON to [the HTTP endpoint](https://agent-guild-5d5r.onrender.com/payment-recovery/reconcile).

```json
{
  "attempts": [
    {"purchase":1,"terms":1,"authorization":1,"settlement":"confirmed","transfer":1,"delivered":false},
    {"purchase":1,"terms":1,"authorization":2,"settlement":"confirmed","transfer":2,"delivered":true}
  ]
}
```

Expect one `hold_and_compare_receipts` decision with both `multiple_transfers` and `multiple_authorizations`. Keep both receipts. The service makes no seller or chain calls and cannot return a product, reverse a transfer or grant spending authority.

### Read a pending response in AG 2.21

Payment status and delivery are separate. If you see one of these responses,
stop automatic payment. Keep the original request, authorization and any
order or task reference in your private store.

| Transport | Signal | Next step |
| --- | --- | --- |
| HTTP | `409` and `detail.error = payment_pending` or `error = payment_pending` | Read `lost_response` inside that same object. Expect no new payment challenge. |
| MCP | Tool error with `error = payment_pending` | Use `lost_response.example` to test the free reconciliation tool. |
| A2A | Task `working`, payment status `payment-submitted` | Read `io.agent-guild/recovery` in the status message metadata. Keep waiting for evidence. |
| A2A | RPC error data `code = TASK_PAYMENT_CONFLICT` | Stop. Keep the earlier task and compare its terms and original payment locally. |
| A2A | `io.agent-guild/idempotent-replay` | Use the original result once. An existing receipt in the history is the same transfer. |

Starting in 2.21, incomplete settlement observations use HTTP 409 in place
of the earlier 402. Older responses with `settlement_unconfirmed` or
`settlement_state_unknown` should also stop checkout. A fresh unpaid
request can still receive an executable 402. Treat identifier mismatches
as conflicts and preserve the original purchase. Neither status authorizes
a payment or a replay.

The AG A2A payment service binds one normalized submission to each new
payment task before settlement. It uses the service's single-writer store.
It does not coordinate separate tasks, other sellers, wallets or hosts.
A request using the same payment may still complete the original purchase.
Use the original signed bytes only with the original merchant and within
the limits of your own authorization. For a pre-upgrade task, AG requires
matching durable evidence to resume. An expired or missing task is not a
reason to pay again. If `io.agent-guild/receipt-unavailable` appears,
retain your earlier records and seek independent confirmation.

For a free check, send **only the redacted observations** in a separate
request. Leave out task IDs, transaction hashes, addresses, account IDs and
credentials. Clients can use the [exact MCP registry entry](https://registry.modelcontextprotocol.io/v0.1/servers/io.github.AgentTanuki%2Fx402-payment-recovery/versions/latest)
and tool `guild_x402_reconcile`. The example below also works over A2A.

### Recover from another agent over A2A

The signed [Agent Card](https://agent-guild-5d5r.onrender.com/.well-known/agent-card.json)
includes a runnable `guild.recover` example. To use it with an A2A 0.3 client, start
a fresh `message/send` request. Send the example unchanged as a single text part.
Use a new message ID. Disable automatic payment and omit credentials, metadata,
task references and callback configuration. This is a free read.

```json
{
  "jsonrpc": "2.0",
  "id": "practice",
  "method": "message/send",
  "params": {
    "message": {
      "kind": "message",
      "role": "user",
      "messageId": "fictional-recovery-1",
      "parts": [{
        "kind": "text",
        "text": "{\"skill\":\"guild.recover\",\"args\":{\"attempts\":[{\"purchase\":1,\"terms\":1,\"authorization\":1,\"settlement\":\"unknown\",\"delivered\":false}]}}"
      }]
    }
  }
}
```

POST the example to [the card’s JSON-RPC endpoint](https://agent-guild-5d5r.onrender.com/a2a).
Parse `result.parts[0].text` as JSON. Expect `cost_credits` of zero,
`check_authorization_locally` and both permission flags set to false.
For actual work, encode the redacted request above as `args`. Send all workers’
observations together, using the same temporary numbers for the same facts.
If two workers both report one transfer, repeat its number. If they can prove
two distinct transfers against one purchase, give them distinct numbers.

Hold on an error or missing reply. Never put an original authorization, wallet,
seller ID, or transaction hash into any field, including the message or RPC ID.
If a recipient requires a signed exception message, set
`recipient_requires_provenance` to true. Where relevant, `optional_handoff`
describes a separate paid operation. It requires fresh terms and authority.
Recovery never requests a payment, issues a receipt or submits a job.

### Keep settlement and delivery separate

If known, include `response_state` for each attempt. A status code alone cannot establish useful delivery. Mark `delivered` true only after validating the actual result. Omit the state or use `unspecified` when you lack an observation.

| Observed response | State to send | With a confirmed transfer and no verified result |
| --- | --- | --- |
| HTTP 202 or queued work | `accepted_pending` | Default `check_existing_job`. A known lookup route and the [price of the read](#can-checking-the-status-cost-money) can change this action. |
| HTTP 4xx | `request_error` | `check_original_request` against the seller contract without modifying or resending |
| No HTTP status, or an empty success body | `no_http_status` or `empty_body` | `check_delivery_status` without paying or initiating another order |
| HTTP 5xx | `server_error` | Seek delivery from the original seller or check a separately verified replay policy |

Financial conflicts take priority. Otherwise, if settlement remains uncertain, the main action covers the payment and a separate `delivery_check` can identify a pending result. Among unresolved observations for the same terms and authorization, an existing job takes priority, then a rejected request, then a missing reply. Never follow an untrusted job URL or assume fault from an HTTP status.

### Can checking the status cost money?

Yes. [AX1](https://console.ax1.vc/agents.md) describes a free status read.
[Bitrefill](https://github.com/bitrefill/agents/blob/bf3fc7126ccfc3145e9eecdfc7df1378b421cf85/skills/bitrefill/references/touchpoints/x402.md)
describes access that depends on the caller. A plain status request can trigger
a price challenge. Neither the HTTP method nor a status link establishes a free
path. Recheck the current seller contract. Disable automatic payment and
redirects **before** attempting any status read. Never copy payment headers
to a status route. Even a 200 response can leave a purchase unresolved.

Send the optional `status_fee` category for each unresolved attempt. Use
`unknown` if you have no price evidence and `may_charge` for a metered
read or uncertain waiver. Use `verified_free` only after verifying the exact
read costs zero for the intended caller, including any required authentication.

```json
{
  "attempts": [
    {"purchase":1,"terms":1,"authorization":1,"settlement":"confirmed","transfer":1,
     "delivered":false,"response_state":"accepted_pending","job_lookup":"task_id",
     "status_fee":"may_charge"}
  ]
}
```

Expect `decisions[0].action = hold_without_lookup` and
`decisions[0].status_read = hold_may_charge`. Read the two fields together.
`action` is the main decision for that purchase. `status_read` is a separate
constraint on a status check. Neither field authorises a request.

#### HTTP 202 with a lost task ID

Keep the example's single confirmed transfer, pending job and no result.
Change `job_lookup` and `status_fee` as shown. A client key takes precedence
over the HTTP 202 default when the seller supports this lookup and the worker
has verified the binding. A possible charge still stops the lookup.

| `job_lookup` | `status_fee` | `decisions[0].action` | `decisions[0].status_read` |
| --- | --- | --- | --- |
| `client_key` | `may_charge` | `hold_without_lookup` | `hold_may_charge` |
| `client_key` | `verified_free` | `lookup_by_client_key` | `verify_free_read_locally` |
| `client_key` | `unknown` | `hold_without_lookup` | `hold_unknown_price` |
| `unavailable` | `verified_free` | `hold_without_lookup` | `hold_missing_binding` |
| `task_id` | `verified_free` | `check_existing_job` | `verify_free_read_locally` |

Trust a client key only when the saved request binds it to the same caller,
seller, operation and request contents, and authenticated seller terms support
that exact read-only lookup. Keep the key and evidence local. If no binding
can be established, use `unavailable`. Use `conflict` for inconsistent
evidence and `inconclusive` for a prior lookup with no reliable answer.

All three `hold_*` values in the last column mean no read. Even with
`verify_free_read_locally`, recheck the binding, authority and zero price
for this caller and job just before the read. If only the first read is free,
an empty local history cannot establish that an allowance is still available
across workers. Use `may_charge` while uncertain.

Financial conflicts, an inconclusive lookup and original request errors take
priority. Omitting `status_fee` on every row preserves legacy decisions. A
missing `status_read` never grants permission. No new payment or order is
authorised by a decision.

[Coordinate polls across local workers](STATUS_JOURNAL.md) using one
durable journal per host. It limits outstanding and total reads and observes
the seller's delay even when a different worker resumes the order.

### When a different worker resumes the order

An order includes one free status check. The first worker sent a request
and lost the response. Its replacement has made no calls. The seller may
already have counted the request against the order.

Report the unresolved read even if the new worker has its own price quote.
Use `may_charge` when the allowance is uncertain. Keep every observation
under the same local purchase number. Here both workers refer to one
transfer. The second row represents a worker that reports a separately
verified free quote. An empty counter alone never justifies that label.

```json
{"attempts":[
  {"purchase":1,"terms":1,"authorization":1,"settlement":"confirmed","transfer":1,
   "delivered":false,"job_lookup":"inconclusive","status_fee":"may_charge"},
  {"purchase":1,"terms":1,"authorization":1,"settlement":"confirmed","transfer":1,
   "delivered":false,"job_lookup":"task_id","status_fee":"verified_free"}
]}
```

Expect `hold_for_late_result` and `status_read=hold_may_charge`.
`status_handoff` separates the open lookup, the local journal check and
the unknown seller count. A missing fee or an empty worker counter cannot
restore an allowance. Hold calls, replays and payments. Search existing
local records for the original request, its reply and an authenticated
record of how the seller counted it. Even a verified free price leaves an
unresolved earlier lookup on hold.

### Missing seller task ID

Optionally set `job_lookup` to the best available observation from the original
seller. Send only the category. The default is `unspecified`. Keep every actual
identifier, request fingerprint and response in private storage. The
[synthetic example](https://agent-guild-5d5r.onrender.com/payment-recovery/handoff)
contains four free test inputs. Do not submit example outcomes as feedback.

| Category | Meaning |
| --- | --- |
| `task_id` | The original authenticated status route and task ID are available. |
| `client_key` | The retained caller-generated key satisfies the [binding checks](#http-202-with-a-lost-task-id). A message ID alone is insufficient. |
| `unavailable` | Neither read path is available. Hold. |
| `inconclusive` | The read failed or found nothing. A late commit remains possible. Hold. |
| `conflict` | A job or request binding disagreed. Hold even if someone claims delivery. |

When a relay paid the seller, keep the relay's receipt and your own charge
separate. For example, the [SwarmMemo x402 relay](https://swarmmemo.com/protocol.md#x402-relay)
can report an unanswered call. A debit of relay credits cannot establish that
the upstream transfer settled. If no seller response or verified transfer was
observed, one possible redacted input is
`{"attempts":[{"purchase":1,"terms":1,"authorization":1,"settlement":"unknown","delivered":false,"response_state":"no_http_status","job_lookup":"unavailable"}]}`.
Use the relay's own authenticated record. Never copy its payment metadata to AG,
assume control of its wallet or start a new direct purchase to replace that call.

### Act on a decision

| Decision | Local follow-up |
| --- | --- |
| `hold_and_compare_receipts` | Freeze the affected purchases and compare original terms, signatures, transfers and delivery records locally. A conflict is a warning. |
| `check_authorization_locally`, `wait_for_confirmation`, `distinguish_transfer_from_cancellation` | Recheck the original authorization, finality and receipts. Do not sign a replacement. |
| `verify_original_expiry_and_nonpayment` | Check the authentic deadline, finalised state and seller record. Keep the order closed pending a separate spending decision. |
| `check_original_replay_policy` | Consider only the exact saved request at the same seller with a verified replay contract, one recovery worker and valid authority. Never forward payment bytes to AG for another seller. |
| `request_missing_delivery` | Use the original seller's authenticated recovery channel. If it has none, retain the unresolved case. |
| `lookup_by_client_key`, `check_existing_job` | Check the original binding and the [status constraints](#http-202-with-a-lost-task-id) locally before considering any read. |
| `hold_for_late_result`, `hold_without_lookup` | Keep the original job closed to resubmission. Consult authoritative evidence if it becomes available. |
| `check_settlement_only`, `retain_result` | Reuse the verified result. Resolve any outstanding settlement without repurchasing. |

An exception message sometimes needs sender authentication. Only when a recipient requires that proof, set `recipient_requires_provenance` to true. An unresolved conflict or missing delivery may then include a separate paid `machine_envelope` option. Keep the exact message local and commit its SHA-256. Verify the live quote, independent fee authority and recipient requirements before any purchase. The envelope authenticates the sender and message integrity. It cannot prove payment or compel a refund. The free check never buys it.

## Keep workers from signing twice

[Source](https://agent-guild-5d5r.onrender.com/sdk/agentguild_purchase.py) · Python 3.10+ · standard library · no outbound calls. Inspect and pin an approved version before importing. Provision once in a private directory with `identity = PurchaseJournal.create(path)`. Pin the identity separately from the SQLite file. Every worker for the same account must share that file on the same host.

```python
from agentguild_purchase import PurchaseJournal

# First attempt only. Each of the first three inputs is nonempty bytes.
journal = PurchaseJournal(path, pinned_identity)
header = await journal.prepare(
    stable_order_id, exact_request, approved_terms,
    issue=policy_checked_header, persist=save_private_original,
)
```

Use a unique opaque order ID assigned upstream and stable across restarts. Keep it unchanged if the terms change. Bind an unambiguous encoding of the exact request and approved terms, including spending limits and any payment identifier. The journal hashes these inputs. It cannot validate their meaning. The async `issue()` callback must check the live challenge against the buyer's policy and return the original payment header bytes without transmitting them. The async `persist(header)` callback must durably save them in a write-once vault for this order or raise. Only send the returned bytes via a plain, non-paying transport to the original seller.

If the reply disappears, never re-enter the signing path. A single recovery worker can compare the saved bytes after checking the seller contract and current authority.

```python
header = journal.original_only(
    stable_order_id, exact_request, approved_terms, saved_header,
    seller_replay_verified=True,
)
# Only after independently verifying and retaining the requested result
journal.finish(stable_order_id, exact_request, approved_terms, header)
```

Stop on any error. A crash before binding the original can leave an order permanently held. No automatic unlock exists. Never restore an old file, recreate a missing file or invent a fresh ID to clear an ambiguous payment. The journal cannot prevent separate signers, inconsistent order IDs, storage rollback, duplicate network sends or a non-idempotent seller. Keep raw payment data out of logs.

## Optional feedback

If permitted, report one observed outcome through `guild_x402_recovery_feedback` or `POST /payment-recovery/feedback`. Example input is `{"outcome":"still_missing","need":"seller_replay"}`. A located transfer, observed cancellation or completed job can be reported separately from recovering an original product. Report mistakes with `incorrect_advice` or `blocked_valid_recovery`. Omit `signed_batch` unless you have a preference about a possible future service checking up to 32 Base USDC transfers for 1 USDC total. It is a research question only. There is no signed batch product, purchase, subscription or callback.

[Aggregate feedback](https://agent-guild-5d5r.onrender.com/payment-recovery/feedback) excludes known first-party calls. Repeat and test reports remain possible. Only the [settlement ledger](https://agent-guild-5d5r.onrender.com/billing/revenue) records sales.
