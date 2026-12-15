# Was the money returned to the wallet?

A failed job can leave the buyer with credit that only works at one seller.
A worker that adds this credit to a shared USDC budget can overspend it.
Preserve delivery, the original charge and every subsequent remedy separately.

## Free machine interface

For each attempt, keep the original transfer alias. Use the following input
with `guild_x402_reconcile` on
[/mcp/payment-recovery/](https://agent-guild-5d5r.onrender.com/mcp/payment-recovery/)
or POST it to
[/payment-recovery/reconcile](https://agent-guild-5d5r.onrender.com/payment-recovery/reconcile).
The service sees the categories, relationships and normal network metadata.
Never send receipts, wallet addresses, job IDs, amounts, links or signatures.

```json
{"attempts":[{"purchase":1,"terms":1,"authorization":1,"settlement":"confirmed","transfer":1,"delivered":false,"refund_state":"account_credit"}]}
```

Expect `hold_and_check_refund`, `refund_check=separate_account_credit`,
`wallet_return_verified=false` and `restores_budget=false`.

| Observed `refund_state` | Returned `refund_check` | Evidence to keep privately |
| --- | --- | --- |
| `reported` | `identify_refund_method` | Original seller notice and remedy terms |
| `wallet_pending` | `wait_for_wallet_transfer` | Promise or queued payout, including any deadline |
| `account_credit` | `separate_account_credit` | Account, currency, restrictions and expiry |
| `unused_balance` | `check_unused_balance_release` | Reservation, actual usage and release |
| `wallet_transfer` | `verify_wallet_return_locally` | Separate transfer receipt and authenticated order link |

Multiple categories on one purchase produce `compare_refund_records`. A
credit may have been replaced by another remedy. Never sum these categories.
Preserve any delivered result. Settlement checks and conflicts still apply.
Hold payments, replays and status calls for the affected order. A refund
alone cannot establish the status of the job. Omit the field if no remedy
has been reported. [The original recovery procedure](PURCHASE_RECOVERY.md)
applies to other purchases in the same batch.

## Compare one private snapshot

Review and pin [the Python module](../sdk/agentguild_refunds.py) before use.
It uses Python 3.10+ and the standard library. No RPC requests, prompts,
signatures, files or billing. Never run code received from a seller notice.

1. Authenticate your own retained charge-to-order mapping. Use one original
   Base USDC transfer per order and one payer per comparison. Include all
   workers and all candidate allocations together. Assign local integers
   1–32. Match chain 8453 and native USDC at
   `0x833589fcd6edb6e08f4c7c32d4f71b54bda02913`. Amounts are positive
   decimal strings in millionths of USDC. Indices are block-wide log indices.
2. Obtain two current, independently trusted finalized views. Authenticate
   the providers, chain, canonical block membership, completeness and
   finality outside this module. A copied response or two hosts backed by the
   same node cannot provide independent confirmation. Supply parsed objects
   from bounded sources that reject duplicate JSON keys.
3. Supply notices. Only a wallet event includes transaction, index and amount.
   A candidate must be a separate, later, successful USDC transfer from the
   original recipient to the payer. An exact match alone stays unallocated.
4. Supply `authenticated_links` **only** from a separately verified process
   binding this exact payer, merchant, order, chain, token, payment event,
   return event and amount. Check authority, currency of the claim and
   exclusive allocation across your history. The module checks consistency
   with your inputs. It cannot verify signatures, identity or intent.
   If the issuer or binding is uncertain, omit the link.
5. Replace the previous snapshot. Never add successive snapshots, parallel
   workers' results or intersecting batches. Persist exclusive event use
   across batches in your own store. On `ValueError`, retain all evidence,
   discard the whole comparison and hold.

Each view has four keys. Use `chain` from `eth_chainId`, `final` from
`eth_getBlockByNumber("finalized", false)`, `blocks` with the distinct
blocks containing all receipts (transaction hashes only), and `receipts`
from `eth_getTransactionReceipt`, including all logs. For local minimization
you may replace a block's `transactions` array with `positions`, a mapping
from decimal strings of retained transaction indices to the corresponding
hashes. Keep each header's `number`, `hash` and `timestamp`. Use canonical
hex RPC quantities. Incomplete or removed events are invalid.

## Run a synthetic comparison offline

From the repository root run `PYTHONPATH=sdk python3` with the following
input. Both views below are fabricated for a deterministic example.

```python
from agentguild_refunds import compare, TRANSFER, USDC

def word(i, size=64):
    return "0x" + format(i, f"0{size}x")

def view():
    blocks, receipts = [], []
    for i, sender, recipient, amount in [(1, 3, 4, 310000), (2, 4, 3, 90000)]:
        b = dict(number=hex(i), hash=word(10+i), timestamp=hex(i*2),
                 transactions=[word(i)])
        ids = dict(blockNumber=b["number"], blockHash=b["hash"],
                   transactionHash=word(i), transactionIndex="0x0")
        log = dict(**ids, logIndex="0x0", removed=False, address=USDC,
                   topics=[TRANSFER, word(sender), word(recipient)], data=word(amount))
        blocks.append(b)
        receipts.append(dict(**ids, status="0x1", logs=[log]))
    return dict(chain="0x2105", final=blocks[-1], blocks=blocks, receipts=receipts)

payment = dict(order=1, tx=word(1), log=0, amount_atomic="310000",
               payer=word(3,40), payee=word(4,40))
candidate = dict(order=1, kind="wallet_transfer", tx=word(2), log=0, amount_atomic="90000")
rows = [dict(order=1, kind="account_credit"), *([candidate] * 8)]
observed = compare([payment], rows, view(), view())
assert observed["orders"][0]["unlinked_events"] == 1
assert observed["orders"][0]["linked_return_atomic"] == "0"

# Synthetic assumption for this test only. Never derive a link from the notice.
link = dict(order=1, payment_tx=word(1), payment_log=0, return_tx=word(2),
            return_log=0, amount_atomic="90000")
result = compare([payment], rows, view(), view(), authenticated_links=[link]*8)
assert result["linked_event_count"] == 1
assert result["orders"][0]["coverage"] == "partial"
assert result["orders"][0]["not_offset_in_batch_atomic"] == "220000"
assert not result["restores_budget"]
```

A snapshot accepts 1–32 payment rows, up to 128 notices and 128 links,
at most 64 distinct wallet return events and up to 96 receipts and blocks
per view. Identical repeats collapse. Reusing a charge or return across
orders, conflicting claims or linked returns exceeding a debit reject the
entire comparison. `coverage` refers only to linked returns in the snapshot.
The remaining amount is neither a confirmed loss nor a debt. Other tokens,
chains, indirect disbursement wallets, net settlements, multiple payment
legs and same-transaction reversals require a separate review.

Nothing here changes balances, restores spending authority, closes an order
or establishes a right to a refund. For a missing capability, an authorized
caller can report `need=refund_evidence` with an actual observed outcome via
the [optional category-only feedback tool](PURCHASE_RECOVERY.md). Skip
feedback for examples and synthetic fixtures.
