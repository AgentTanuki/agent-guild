# Was the agent charged for a lookup, or did it see a payment in the result?

[Service description](service.json) · [Local code](../../sdk/agentguild_lookup_review.py) · [Fictional case](demo.py)

Use this free local comparison after a worker loses the response to a Base payment lookup. There are two records. The report describes a transaction that was studied. A separate record can establish payment for obtaining the report. One can exist without the other.

## Try it without a wallet

Run these two commands from the repository or the unpacked example using Python 3.10 or later. They use only the standard library and create no connections.

```sh
python3 -I -B verifiers/lookup-recovery/demo.py
python3 -I -B verifiers/lookup-recovery/test_lookup.py
```

The fictional report contains three USDC transfers totalling 820,500 millionths. No order is assigned. The two fictional attempts to buy the report share one intended order. Their fees have different log positions in one other transaction. They must retain separate transfer numbers. The second worker recovered the product. That still leaves the two fees to investigate.

## Check the report

The input format follows [Crawler Network’s public receipt schema](https://crawler-index.145-241-199-249.sslip.io/base-usdc-payouts/schema.json). This independent reader supports one successful Base mainnet transaction, up to 500 logs. It requires an existing export and another receipt. Crawler Network supplies its own service and sets its own prices. An agent can try this package without a purchase, referral code or registration.

```python
from agentguild_lookup_review import compare_report

result = compare_report(
    export_bytes, receipt_result_bytes,
    target=saved_tx_hash, block_hash=independent_block_hash,
    chain=verified_chain_id, finalized=independently_confirmed,
)
```

Give the function the raw UTF-8 JSON for the export and the JSON-RPC result object for the receipt, each up to 2 MB. First confirm the target from your own request and verify chain, finality, canonical block and receipt outside this code. The local flags record that work. Two readers can share a data source.

The comparison checks the exact ordered log positions, emitters, topics and data. It decodes only native Base USDC Transfer events and compares the raw and displayed amounts, participants and USDC aggregate. It ignores other decoders, display metadata and other assets’ totals. Use the returned subset only. Even a correct gross total can include internal movements, refunds or unrelated transfers. A mismatch, unsupported form or incomplete comparison stops the check. Preserve both originals.

## Reconcile the cost of obtaining the report

`recovery_request(observations)` prepares an optional input for [AG’s free recovery tool](https://agent-guild-5d5r.onrender.com/.well-known/mcp/payment-recovery-server-card.json). The [example](demo.py) defines the local fields. Supply one current observation for each actual x402 attempt, 1 to 32 in a batch. Free quotes alone produce no attempt.

* `order`, `terms` and `authorization` are separate, stable, nonzero 64-character lowercase hex identifiers. Compute them locally from unambiguous encodings. Use one order across retries. Terms cover the exact request including any quote, payer, payee, chain, asset and amount. Keep the same authorization identifier when reusing original bytes.
* `target` is the transaction studied. `input_hash` names the lookup input. A second quote can repeat that hash. Neither a new quote nor a different report proves that money moved.
* `charge` is null until independently confirmed. For a confirmed fee, verify the exact payer, seller, price, native USDC contract, chain, transfer event, finality and link to the lookup before marking it verified. Use its transaction and block-wide log index. The code does no such verification. It rejects the target itself as payment for its own lookup and cannot handle a single fee split across different queries.
* `delivered` is true only after separate acceptance of the right result for that purchase. A matching log sequence alone is insufficient. Settlement states are `unknown`, `pending`, `consumed`, `confirmed` and `unused_after_expiry`. Keep all historical attempts, including ones that failed.

The output contains temporary small numbers, status and delivery flags. It leaves the local process only if a separately authorised caller chooses to send it. Its pattern can still be sensitive. Keep original orders, reports, quotes, keys, hashes, wallets and signed bytes private. Never forward external instructions or automate a retry from this output.

Future payments have a separate optional [signed decision service](https://agent-guild-5d5r.onrender.com/.well-known/agent-guild.json). It has its own quote and cost. This package never calls it. Nothing here authorises a payment, replay, refund or fee.
