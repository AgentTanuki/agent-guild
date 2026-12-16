# A worker sees an unfunded job after a deposit

A coordinator sees `funded=false` with no transaction link and considers
funding the job again. The next worker needs to separate three questions.

1. Does the published address hold a deposit under the exact job key?
2. Does the funding receipt show both the token transfer and the job event?
3. Does the platform associate this transfer with this order?

This offline reader compares those observations. It **never authorizes work,
a payment, a refund, a claim or a retry**. It cannot establish who owns a
job or received its proceeds. Leave funds alone while evidence is incomplete.

## Run the fictional example

Python 3.9+ and `eth-hash` with a Keccak backend are required. The AG service
environment already supplies them. A separate environment can use
`python3 -m pip install 'eth-hash[pycryptodome]>=0.7,<1'`. From the repository root
in the chosen environment, run the following synthetic checks. They need no
account, credentials, remote service or RPC.

```sh
python3 -m unittest discover -s verifiers/escrow-deposit
python3 - <<'PY'
import sys
sys.path.insert(0, "verifiers/escrow-deposit")
from test_deposit import T, CARD, YES, sample
from sdk.agentguild_escrow_deposit import assess

result = assess(T, CARD, sample(), sample())
assert result["status"] == "deposit_despite_unfunded_listing"
assert result["net_atomic"] == "1900000" and not result["assigned"]
assert not result["authorizes_payment"]
print(result)
linked = assess(T, YES, sample(), sample())
assert linked["status"] == "listing_and_deposit_agree"
assert not linked["worker_payment_proven"]
PY
```

The two fixtures model two readers. In production, two copies of a response
are still one observation. The comparator cannot authenticate a reader or
prove that the supplied block is final.

## Keep the trust inputs separate

Use this only with a verified Base escrow whose interface and job-key
convention match the following exact shape. Confirm the correct deployment,
asset, original agreement, any amendments, and finalized canonical chain
independently. Obtain the contract from trusted configuration and retain the
original job ID. A public job ID can be used by an unrelated depositor.
Keep addresses and receipts local.

* The job key is Keccak-256 of the 32 lowercase ASCII hex characters of the
  UUID after removing its hyphens. Raw UUID bytes, the dashed string and NIST
  SHA3-256 all give different results.
* The getter is `escrows(bytes32)`. Its ten ABI words encode poster, agent,
  net, fee, deposit timestamp in seconds, assigned, released, refunded,
  disputed and dispute resolved. The first two are addresses, the next
  three are unsigned integers and the last five are booleans.
* A direct deposit has exactly two logs. The first is a Base USDC Transfer
  from the poster to the escrow for the gross amount. The second is
  `Deposited(bytes32,address,uint256,uint256)`, with indexed job key and
  poster followed by net and fee. Both amounts must match the getter.
  Log indices are block-wide. Relayers, nested transfers and other contract
  formats require separate evidence.
* A fee observed in the deposit does not show whether or when it was
  withdrawn. The reader makes no assumption about a universal fee rate.
  Enter the agreed fee in atomic units when known. Supply the expected
  poster independently if available. The result exposes both check flags.

## Connect two readers

Import `Terms`, `Listing`, `Read`, `lookup` and `assess` from
`sdk.agentguild_escrow_deposit`. Supply only ordinary, strictly parsed data.
Reject duplicate keys, noncanonical quantities and oversized input at
ingestion. The reader never deserializes untrusted text or follows URLs.

1. Build `Terms(job_id, escrow, gross_atomic, height, block_hash,
   expected_poster=None, expected_fee_atomic=None)` from your retained evidence.
   The ID is a lowercase dashed UUID. Monetary inputs and height are integers.
   Pin a finalized Base height and hash. Use lowercase prefixed hexadecimal
   addresses and hashes, and retain the observed listing time separately.
2. Build `Listing(funded, transaction)` from the job record. Use a boolean and
   either the exact lowercase transaction hash or `None`. Missing or malformed
   flags should halt processing. Do not silently default them to false.
3. For each independent approved reader, obtain chain ID, header and the
   result of `eth_call` with parameters from `lookup(terms)`. Retain the actual
   query. Read the same height on each provider and reject any fork. Check the
   transaction against the canonical block on both readers. Require a trusted,
   fee-free read path with no signing or automatic payment.
4. Build each `Read(chain_id, head, query, result, receipt, deposit_block)`
   with integer chain ID and unmodified JSON-RPC result objects. The view
   result is a hex string. A worker with only state may omit both receipt
   and deposit header. If a listing has no hash, use the original funding
   record or an exact job event from the approved escrow. A time or amount
   match on its own is insufficient.
5. Call `assess(terms, listing, first, second)`. Preserve the evidence alongside
   the result. If more than one deployment, deposit or job could apply, keep
   the whole case open until the assignment and original transfer are linked.
   A single call covers one escrow address at one height.

| Status | What the worker can conclude |
| --- | --- |
| `deposit_despite_unfunded_listing` | A matching deposit and an unfunded flag coexist. Reconcile the association. |
| `listing_reference_missing` | Funding was advertised but the transaction link is missing. |
| `listing_and_deposit_agree` | The listed reference and deposit agree. Check assignment and terminal status separately. |
| `terms_conflict` | At least one expected field differs. Preserve the discrepancy. |
| `receipt_needed` | A stored amount alone cannot establish the original transfer. |
| `listing_only` | A claim or reference exists with no deposit state at this cutoff. |
| `empty_at_cutoff` | This lookup returned zeros. Other contracts, keys or later transactions may exist. |
| `indeterminate` | Inputs are invalid, incomplete, inconsistent or outside the supported format. |

The returned `released` and `refunded` flags describe stored state. Inspect
the actual transfer to verify a worker payment or return. A timeout, process
failure or absent result must keep the case unresolved.
