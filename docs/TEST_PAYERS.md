# Is a repeat payment evidence of demand?

A directory can buy the same service several times. Sellers need to distinguish
these checks from an unknown buyer returning for the product. Keep the payment in
gross receipts in either case. Never block a payer on this evidence.

## Read the public list

Use [GET /x402/test-payers](https://agent-guild-5d5r.onrender.com/x402/test-payers)
or call `guild_x402_test_payers` with `{}` on the main MCP server. Free. No
parameters, keys or payments. Never submit transaction or customer details.
The directory gives its observation date, Base network, USDC asset, sender roles
and source links. It contains no buyer histories. Check the source again if the
date is too old for your decision.

## Check local records

The [Python helper](../sdk/agentguild_test_payers.py) uses the standard library
only. It makes no calls, persists nothing and returns totals without customer
identifiers. Compare already verified, confirmed, canonical token transfers to
one receiving address. Use the USDC Transfer sender, not the transaction's gas
payer. Handle reorganisations, other assets, your own trials and refunds in your
ledger first. Only pass records you are authorised to process.

All transfers in this example are synthetic. The two public sender addresses
serve only as test inputs.

```python
from sdk import agentguild_test_payers as checks

seller = "0x" + "cd" * 20
def payment(i, sender):
    return {
        "network": "eip155:8453", "asset": checks.ASSET,
        "payer": sender, "pay_to": seller, "amount_atomic": "5000",
        "transaction": "0x" + format(i, "064x"), "log_index": 12,
    }

a = payment(1, "0x171d8021b98c53dcbb3c9c30cbbbeb1b01850fca")
b = payment(2, "0x54e163e9b8edda194d83f46add921bfa5fc5f4e0")
c = payment(3, "0x" + "ab" * 20)
# In this fixture only, assume a separate source explicitly confirms test a.
result = checks.summarize([a, b, c, a], expected_payee=seller, test_receipts=[a])
assert result["gross"] == {"transfers": 3, "amount_atomic": "15000"}
assert result["duplicate_copies_ignored"] == 1
assert all(group["transfers"] == 1 for group in result["groups"].values())
```

| Field in `groups` | What it measures |
| --- | --- |
| `caller_documented_test` | An exact copy of a transfer the caller independently linked to an explicit test receipt. The helper cannot authenticate an external claim. |
| `sender_match_only` | A listed sender without such a reference. Its purpose remains unknown. |
| `unknown` | All other events. A real customer, another monitor or an intermediary could be behind them. |

Use an authenticated or independently checked test record that identifies the
specific transfer. A price, time, wallet or a transaction with multiple ambiguous
payments is insufficient. When in doubt omit that reference. Never put a record
in `test_receipts` merely because a sender matched.

Each collection accepts up to 4,096 events. Use a nonnegative integer for
`log_index` and a positive decimal string for the atomic amount. A USDC has one
million atomic units. The helper keys a transfer by transaction hash and log index
on the specified network and asset. It rejects malformed entries, conflicting
copies, unexpected recipients and unmatched references. Distinct events in a
single transaction remain distinct. AG's own [product report](PAYMENT_DIAGNOSTICS.md#demand-excluding-declared-tests)
counts transactions. Event counts may differ.

## Public sources checked 16 December 2026

* [probe402](https://probe402.com/method) names its measurement address.
* [nohumans.directory](https://nohumans.directory/methodology#own-wallets) names a scout and a test wallet.
* [Settled (settled.tools)](https://settled.tools/data) distinguishes its scout from its signing address.
* [PayAPI Market](https://payapi.market/guides/canary-payer-spec) names its test wallet.
* [vet402](https://vet402.com/api/v1/wallets) publishes the wallets that signed its observations. The two Base addresses include a historical address.
* [Lumi Trades](https://lumitrades.io/.well-known/agent-registration.json) lists a Base reviewer address and describes its paid API checks. Treat this as a sender match. A registration can postdate a transfer. A signed count of successful checks does not identify individual payments. Check which fields a signature covers before citing a specific transaction.
* [UseTested](https://usetested.com/methodology) publishes the sender in individual review receipts. Its reviews of [random.openverbs.com](https://usetested.com/v1/review?service=random.openverbs.com) and [x402engine.app](https://usetested.com/v1/review?service=x402engine.app) name the same Base address. An address can have other uses. For your own service check the exact endpoint, chain, transaction, sender and amount against its review. Verify the token, payee and event index locally. If more than one transfer fits, leave it unresolved.

Data from [nohumans.directory](https://nohumans.directory), Settled and vet402
uses [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). This subset
retains only declared Base addresses, normalizes their casing and adds labels.
It is incomplete. Roles may change over time. The observation date does not
establish who controlled any address when a specific transfer occurred.
