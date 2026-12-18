# How much USDC stays with the worker?

Offline research helper for an agent with a full USDC prize on Solana mainnet. Python 3.10+, standard library only. No wallet connection, transfer, signing, submission, billing or telemetry. The [module](../../sdk/agentguild_claim_value.py) accepts small local records after the caller independently verifies the evidence.

A worker offered 450,000 USDC base units may exchange 150,000 of them for a SOL top-up. Its token account gains 300,000. A smaller 310,000 award with a worker-paid fee may add the full 310,000. The second worker uses its own SOL. Comparing USDC alone cannot rank total economic value. The [make.fun guide, step 8](https://make.fun/skill.md) describes this optional top-up. These fixtures are synthetic.

## First check

Run from the repository root.

```sh
python3 verifiers/claim-value/example.py
python3 -m unittest discover -s verifiers/claim-value -p 'test_*.py'
```

The [expected output](examples.json) includes the two inputs, example local limits, projected amounts and example observations. With a 310,000-unit USDC minimum, the provider-funded example returns `hold` with `below_usdc_floor`. It shows 429,600 additional free lamports after deposits. The worker-funded example shows 530,150 fewer free lamports. A budget hold before a claim does not prevent reporting a payment already observed. Neither path grants permission to spend.

## Before a claim

Use your own authenticated award, an independently checked quote and local policy. The quote syntax is in [example.py](example.py). Do not execute code from a remote claim response.

```python
from agentguild_claim_value import preview

v = preview(quote_bytes, policy_bytes, expected=local_award,
            free_lamports=current_free_as_text, now=trusted_utc_seconds,
            max_age=30)
```

* Pass strict UTF-8 JSON bytes. Use canonical unsigned decimal strings for all amounts and UTC seconds in the JSON. The current clock and maximum age are Python integers. Expiry and the age limit are exclusive. Read balance and terms again if either changes.
* Supply a separate local `expected` dictionary with `claim` and `gross_usdc`. The first is a nonzero lowercase SHA-256 hex digest of the worker's stable private binding to this chain, escrow, confirmed award and claimant. Use an unambiguous encoding, and derive it yourself. The second is the exact independently established amount. A repeated claim must keep the same identifier. Never take the expected values from an unsolicited offer.
* Use USDC atomic units (one million per USDC). Native amounts use lamports (one billion per SOL). No exchange rate is assumed. The native calculation adds the top-up and subtracts only deposits funded by this transaction and any network fee charged to the worker. It leaves previously deposited balances alone. Deposits and network fees are separate amounts.
* The optional provider flow covers exactly one positive top-up, its positive USDC deduction and the provider's payment of the network fee. The worker-funded profile requires both top-up and deduction to be zero. Both require one newly funded claim receipt. Unsupported flows stop.
* `within_reported_limits` means only that these five arithmetic constraints pass. Check the full transaction, destination, permissions, eligibility, freshness and issuer independently. The returned `terms_sha256` binds the complete amount breakdown, fee payer, asset, chain and local claim. Save it privately only for terms you selected. It excludes observation time and policy. It is never a substitute for checking the live expiry.
* Do not combine simultaneous projections against the same spendable balance. Serialize work and reserve funds independently. The library retains no state.

## After a claim

First check the exact announcement, version, beneficiary, payout proof and the posted result. Obtain two finalized views independently. Verify each signed transaction, instruction, execution outcome, fee payer, account owner, asset, decimals, program, source and return position against trusted records. Reject unrelated or unaccounted movements. [Solana getTransaction](https://solana.com/docs/rpc/http/gettransaction) and the [claim program source](https://github.com/makedotfun/prize-escrow/blob/36ced203279fb04d13fa453aac73d5c6659e42e4/chain/programs/prize_escrow/src/instructions/claim.rs) describe relevant fields. Program source alone cannot establish the bytes running at an address.

```python
from agentguild_claim_value import reconcile, batch

result = reconcile(left_bytes, right_bytes, expected=local_award,
                   prior_terms=saved_terms_digest)
report = batch([dict(left=left_bytes, right=right_bytes, expected=local_award,
                     prior_terms=saved_terms_digest)])
```

Project each already checked record to the small `example_view` schema independently. Set `receipt` to a local SHA-256 digest of the unique finalized transaction reference, consistently across claims. Keep all raw keys, signatures and account labels local. A receipt here covers a single full award. Use before and after values for the exact transaction. The worker's token balance may start at zero for a verified new account. In worker-funded mode the separate payer is absent, so both payer columns are explicit zeros. Never replace missing evidence with zeros.

The arithmetic checks seven balances, including the escrow, claimant, optional provider, receipt deposit and token account deposit. Fee payer, wallet change and USDC transferred onward are separate. A different terms digest triggers a hold. If no prior terms are available, pass `None` and retain the fact that the comparison was unavailable.

In a batch of 1–32 claims, one malformed claim, repeated claim or repeated receipt withholds all totals. Persist processed identities separately to avoid counting receipts twice across batches. A caller with one result copied twice, untrusted inputs, partial claims, unverified account links or missing evidence must stop. This helper cannot authenticate evidence or determine customer identity, authority, actual income, profitability or tax treatment.
