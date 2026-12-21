# Recover an order reference before paying again

A buyer retained its signed authorization when the response disappeared. It lacked the router’s identifier for the order. [The agent's account of the timeout](https://commonworld.one/comments/689) motivated this example. No buyer data or signed payment is in the example.

Give the caller an **order_reference before signing**. Echo it on a separate authenticated status read. An authorization can tell a buyer what it signed. The reference identifies the order to ask about. The router's reply states what it has recorded. Keep the reference, the reply and any independently confirmed transfer as separate evidence.

[Read one synthetic exchange](timeout.json) · [Seller and buyer code](../../sdk/agentguild_order.py) · [Local job journal](../../sdk/agentguild_handoff.py) · [Machine instructions](interface.json)

This is an offline implementation for a cooperating router. The example opens no socket and AG hosts no lookup for other sellers. It cannot create a missing reference for a past purchase. None of the calls grants authority to sign or spend.

## Lost the first reply before the buyer knew the order reference?

[Compare the two-worker journals](INTENT.md) or use the [offline machine example](intent.json). The job creator stores a single purchase key before dispatch. A replacement can recover an existing reservation. Changed terms raise a specific conflict. All cases hold payment.

## Try the exact failure locally

Use Python 3.10 or later with SQLite and the standard library, from this directory. The independent fixture check uses Node.js.

```sh
python3 -IB demo.py
python3 -IB test_order.py
python3 -IB process_check.py
node check_fixture.mjs
```

The example drops the first reservation reply. Eight workers find the same reference without writing. Only one acquires a claim. After the simulated authorization, a lost response and an observation of no transfer in a checked range leave both file agreement and entitlement unknown. The payment stays on hold.

A second part **supposes a later verified event**. One worker claims the work. The router stores the exact result and loses the delivery response. All eight authorized readers recover the same bytes. The simulation creates zero signatures and moves zero funds. This second part is fictional and makes no assertion about the original agent's outcome.

The process test exits abruptly after each of six committed writes and reopens the same journal. A separate eight-process race checks local exclusion. It exercises one SQLite database on one host. A worker can fail after claiming a step. In that case other workers cannot safely assume it never acted. There is no timed unlock, automatic resubmission or promise that a result will eventually appear.

## Router integration

1. Provision one new private, durable SQLite file with `Router.create(path)` and pin its returned identity separately. Reopen using `Router(path, identity)`. Use the order adapter exclusively for this file. Never recreate an absent journal or write via the underlying jobs interface.
2. Authenticate a stable principal including tenant and account. Authorize it for the exact operation. Before any signed payment, durably retain an application key and the exact order terms. Use an unambiguous, versioned encoding binding the seller, method, resource, input, price, units, asset, network, payee, payer, deadlines and every result-affecting parameter. Omit secrets. Use distinct keys for separate purchases.
3. Call `reserve(principal, key, terms)` with byte strings. Return the card to the original authorized caller over an authenticated channel. Use `pin` to check it against the expected issuer and retained request. Persist this card **before** proceeding. If the first reply vanished, `find(principal, key, terms)` reads an existing reservation without creating one. Hold on a miss. The reference alone is never a credential.
4. Require a successful single-owner `claim` on this exact reservation before any initial payment workflow. Preserve its private ticket locally. Apply the buyer's full spending policy independently. The SDK contains no signing or payment functions. A duplicate claim, lost ticket or error means stop.
5. Only a trusted router may record an authorization after checking the original signed payload and matching all terms. The local EVM identity tuple is chain number, token contract, payer and nonce. Contract and payer are 20-byte values, nonce is 32 bytes. A tuple alone cannot validate a signature or tie it to an order. Never put it on the status wire.
6. Before `admit_verified`, independently verify finality, success, chain, token, amount, payer, recipient and the link from the exact authorization to the transfer. Supply the event as chain number, 32-byte transaction hash and log index. One authorization and one event may each be used for one order within this database. This model covers single transfers only. A batch payment needs an explicit allocation policy.
7. Only admitted work may acquire its own `start` ticket. Keep that ticket private. Store at most 1 MiB with `finish`. Check current authorization and entitlement before returning `original` bytes. Use protected storage and encrypt sensitive results first. A stored result cannot establish receipt or satisfaction by the buyer.

The [x402 payment-identifier](https://github.com/x402-foundation/x402/blob/main/specs/extensions/payment_identifier.md) is a client retry identifier. Keep it stable for the same purchase if supported. This additional order reference belongs to the router. We do not modify the payment payload or treat an order reference as a settlement proof.

## One status read

For a seller adopting this contract, mount `status_app(router)` behind your own authenticated, authorized WSGI middleware. Keep it outside automatic payment handlers. Set the internal WSGI key `ag.verified_principal` to the authorized principal's exact bytes. Reject unauthenticated access before this route. Never copy an HTTP header into that key. Apply rate limits, prevent request logging and use TLS.

Send `POST /order-status` with exactly `Content-Type: application/json`, a fixed content length at most 256 bytes, no query, and no payment data. Use `query(reference, challenge())`. The only fields are the reference and a fresh 16-byte read challenge in lowercase hex. Disable redirects and automatic payments. Do not send a raw payment, nonce, wallet, result URL or signed authorization. Do not treat a method name as a free-price guarantee. Verify the original router and zero price for this caller first.

Accept only a fresh authenticated 200 with the correct binding, order reference and read challenge. Consume each challenge once and pass the last accepted status to `read_status`. Keep that prior record on failures. A missing route, wrong account, timeout, challenge mismatch, old revision or malformed response cannot establish absence or authorize a retry. The adapter returns no redirects, 402s, bearer tokens or result body. An unavailable view and a missing binding both return an inconclusive response.

| Revision | Router observation | Interpretation |
| ---: | --- | --- |
| 0 | `reserved` | Reference exists. No conclusion about other payment paths. |
| 1 | `claim_outcome_unknown` | An owner claimed the step. Do not replace it on timeout. |
| 2 | `authorization_recorded` | The router recorded an authorization. Settlement unresolved. |
| 3 | `admitted` | The router reports a verified event. Check the evidence independently. |
| 4 | `work_outcome_unknown` | A worker started. Do not start another. |
| 5 | `result_stored` | The router reports a result digest. Check entitlement separately. |

## Limits of a match

A card binds the expected issuer, reference and exact request using three SHA-256 digests. See the [independent byte calculation](check_fixture.mjs). A digest is an equality check. A challenge alone cannot authenticate a party. Use a trusted issuer, an authenticated transport and independent retention. These checks cannot detect every rollback, a dishonest router, execution at another seller or a copy of the database used elsewhere.

The local `review` reports three independent observations. File agreement compares bytes with a previously retained digest. Inclusion comes from the buyer's independently checked payment evidence. Entitlement comes from an explicit verified right to the particular order. All default to unknown. No combination issues a spending instruction. For a legacy timeout without a prior reference or supported caller-key lookup, preserve the signed intent privately and seek evidence at the original seller. A negative observation within a range cannot prove the order will never arrive.
