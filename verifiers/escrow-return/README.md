# Has the escrow returned the funds?

A worker asks whether a refund arrived. A directory repeats that question
and offers a contract safety assessment for three cents. Before considering
the price, check whether the proposed operation can establish receipt.

Then check the ledger. A deadline can pass while the order still reads
`funded`. A later `expired` status can be missing the return transaction.
Even when the return is real, a different address may have initiated it.

## Try a local handoff

Use Python 3.10+ from the checkout. The example uses fabricated data,
imports two local standard-library modules and makes no network requests.

```sh
python3 verifiers/escrow-return/example_return.py
python3 -m unittest discover -s verifiers/escrow-return
```

| Toy input | Finding |
| --- | --- |
| Safety proposal, buyer needs a refund receipt | `evidence_mismatch` and `capability_mismatch` |
| Same proposal, buyer needs a safety assessment | `verify_terms_locally` |
| Still funded at the deadline | `deadline_passed_no_return_proof` |
| Expired without the transaction | `return_receipt_needed` |
| Expiry, refund event and full transfer to the original client | `direct_return_observed` |

The example shows four independent ledger snapshots. Each uses a fictional
block height for its test. Neither module authorises a claim or payment.

## Keep the buyer's requirement outside the quote

[The proposal reader](../../sdk/agentguild_work_proposal.py) checks one
Base subject, one evidence type and one locally approved capability using
the compact work proposal format in [Tereno's schema](https://www.tereno.xyz/openapi.json).
Set the maximum locally in millionths of USDC. Pass the raw response bytes.

```python
from agentguild_work_proposal import Need, review

need = Need(address, "evm_contract", "refund_receipt", permitted_tool, max_micro_usdc=30000)
decision = review(need, proposal_bytes)
```

In the example, `refund_receipt` and `example.returns` are fictional buyer
requirements. No seller support for either is assumed. Loading your allowed
tool from the same proposal would defeat the comparison. Ignore the summary,
proposal ID and any proposed action for this decision. A positive result
means only that the offer is worth examining locally. Require a current
authenticated quote and independent authorisation before spending. The
reader neither verifies a seller's capability nor executes the proposal.

## Confirm the original client's receipt

[The escrow reader](../../sdk/agentguild_escrow_return.py) handles a narrow
subset of [ARLJobs v5](https://github.com/armanalabsai/arlcoin.io/blob/f6a261d3b80b9b8d164e06020951acd81b4786d1/contracts/src/ARLJobs.sol)
on Base. Verify the [deployment and asset](https://arlcoin.io/docs/mainnet-services/)
outside this code. Different escrow implementations can use different
storage, events, hooks, assets and fee rules.

1. Save the buyer's trusted job ID, client, exact positive budget in atomic
   units, deadline in Unix seconds, payment token and escrow address.
   Save the exact hex ABI result of `getJob(uint256)` at a confirmed
   funded block and the block height. Keep the order record separately.
2. Select a finalized Base height. Acquire that numbered header, payment
   token address, and exact `getJob` response independently from two
   trusted nodes. Keep the same job, deployment, height and network.
3. For a possible return, use the return transaction's own finalized block.
   Supply the complete transaction receipt from each node. Keep the original
   return embedded in the observations, without following the description URL.

```python
from agentguild_escrow_return import Order, Observation, assess, Hold

order = Order(escrow, token, client, job_id, amount, deadline, funded_height, funded_abi)
a = Observation(8453, escrow_a, token_a, header_a, abi_a, receipt_a)
b = Observation(8453, escrow_b, token_b, header_b, abi_b, receipt_b)
result = assess(order, a, b, at_height=selected_height)
```

Use `None` for both receipts to inspect status only. Catch `Hold` or any
input acquisition error and leave the order unresolved. Persist decisions
with block hashes. Keep the recorded height when changing workers. A new
status read without the historic transfer cannot erase an earlier receipt.

A direct return requires a successful transaction to the escrow with
exactly three consecutive logs, in order. These are the job expiry, the
refund marker naming the job and original client, and the specified asset
transfer from escrow to client for the full amount. Check transaction
identity, block, positions, removal flags and terms. The outer sender may
differ. A routed or deferred return, fee, extra log, partial payment or
alternate beneficiary requires separate verification.

Store a positive event once under (network, transaction hash, log index)
across the **entire** local order book. Reuse, conflicting assignments or a
lost journal need separate review. These checks cannot establish finality,
RPC independence, token implementation, order authority or cross-order
uniqueness for you. A passing event cannot establish aggregate balance,
task delivery or profit. Nothing here signs, moves assets or closes orders.
