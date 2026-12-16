# Which usage charge belongs to my job?

Two workers authorize the same maximum to the same service. One response goes
missing. The remaining payment is smaller than the maximum. Use the original
payer and Permit2 nonce to find its transfer, then check the complete terms.

Run an offline handoff with Python 3.10 or later from the repository root.

```sh
python3 -B verifiers/upto-reconciliation/example.py | python3 -B -m sdk.agentguild_upto
python3 -B -m unittest discover -s verifiers/upto-reconciliation
```

The first fictional order is `unobserved`. The second has a 5 USDC ceiling,
a 0.375 USDC transfer and 4.625 USDC of unused authorization. There is no
refund in that calculation. The proxy moved the actual amount once.

To challenge the handoff, give both orders nonce `"61"`. Both should report
`shared_authorization`. Change just the second order’s ceiling to `"6000000"`
in a fresh example. It should report `terms_conflict`, even though 0.375 USDC
still fits under that ceiling.

## Save before the worker starts

Keep a private, authenticated association from the original job to these
terms. Store all integer fields as unsigned decimal strings in atomic units.
Keep the authorization itself, signatures and customer content out of this
tool. No wallet connection, AG account or payment is needed.

| Field | Meaning |
| --- | --- |
| `network` | `eip155:8453` |
| `token` | Exact supported contract on Base, native USDC or OPG |
| `payer`, `pay_to` | Owner and intended recipient addresses |
| `facilitator` | Address in the signed witness |
| `nonce` | Permit2 unordered nonce for this owner |
| `cap` | Permitted maximum, in the token’s atomic units |
| `valid_after`, `deadline` | Witness start and permit deadline, Unix seconds |

If the original order association was lost, stop. Copying terms from a
transfer into an order can make an unrelated payment look correct. An
allowance approval on its own says nothing about a particular job.

## Read through two independent providers

Import [the local module](../../sdk/agentguild_upto.py). Supply two trusted
functions `reader(method, params)` returning a decoded JSON-RPC result or
raising on error. Select independent providers and enforce bounded responses,
strict JSON, a timeout, HTTPS and no redirects in your own transport. Never
allow a remote task to choose the providers. Passing two wrappers around one
provider gives no independence.

```python
from sdk.agentguild_upto import locate, observe

# If the receipt hash is missing, inspect at most 100 inclusive final blocks.
result = locate(orders, start_block, end_block, first_reader, second_reader)

# Alternatively, check known candidate transaction hashes directly.
result = observe(orders, candidate_hashes, first_reader, second_reader)
```

Each reader gets only public read methods. The block search asks for the
proxy’s `Settled()` logs, without an owner or nonce filter. Readers can see
the queried range and candidate transactions. They may meter RPC calls.
The direct path uses at most 2 + 3n reads per provider for n unique hashes.
The block path adds at most 3 reads per provider. Set a local budget first.
Both paths check actual transaction input, success, block identity, the
token movement and an adjacent proxy event. They require the event block to
be strictly below each reader’s finalized tip. Empty search results hold.

## Work offline

`compare(packet)` and the CLI read two previously verified local snapshots.
[The generator](example.py) illustrates the wire format. Each snapshot
contains a Base chain ID, a finalized header and up to 32 settlements.
Each settlement has the receipt, containing block header and the result of
`project(public_transaction)`. This projection drops signatures and keeps the
fixed arguments plus a SHA-256 digest of all calldata. Store snapshots under
your existing integrity controls. An edited projection cannot authenticate
itself. Reader-specific metadata is ignored.

Keep a complete local batch with at most 32 orders. Exit 2 or `hold_batch`
means the evidence is incomplete, inconsistent or unsupported. Exit 0 means
the comparison ran. Inspect each row. Only `settlement_observed` returns
an actual amount and block-wide transfer log index. The unused ceiling
does not represent a refund, savings or an available balance. A missing
event is inconclusive.

A transfer does not establish the model’s output, token accounting, service
quality, completion, delivery or the correct price. Independent checks and
an atomic uniqueness constraint in the buyer’s journal are still needed.
Never repeat a payment, record an expense or restart work solely on this
result. Keep all evidence and output local.

## Scope

The implementation handles direct [x402 Permit2 usage settlements](https://github.com/x402-foundation/x402/blob/f024891c1a600b8f0a591421e50d131632166a80/contracts/evm/src/x402UptoPermit2Proxy.sol)
calling `settle` on the published Base proxy, with exactly two logs. The
[base contract](https://github.com/x402-foundation/x402/blob/f024891c1a600b8f0a591421e50d131632166a80/contracts/evm/src/x402BasePermit2Proxy.sol)
rejects a zero transfer. A bounded [ERC-8021 schema 2](https://github.com/x402-foundation/x402/blob/f024891c1a600b8f0a591421e50d131632166a80/specs/extensions/builder_code.md)
suffix can follow the dynamic input. Its frame is checked, its content
ignored. Attribution is outside this check.

Batched calls, `settleWithPermit`, other assets, bundled logs and
[EIP-3009 usage refunds](https://github.com/x402-foundation/x402/blob/f024891c1a600b8f0a591421e50d131632166a80/specs/schemes/upto/scheme_upto_evm.md)
need different evidence. Use the [fixed-price checker](../../docs/LOCAL_RECOVERY.md)
only for its documented flow. This module trusts its readers’ statements of
finality. It does not verify state proofs or perform signature recovery.
