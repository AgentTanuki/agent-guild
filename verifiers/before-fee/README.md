# A different sample at the same price

Can a second worker reject a perfectly readable offer for the wrong sample
before paying for a decision? Use [pair.json](pair.json) as synthetic input.
The buyer asked for blue. The second offer changes only the sample in the
URL. Both offers keep both ordered `part` values.

With Node and the locked verifier dependencies already installed, run from
the repository root.

```sh
node verifiers/before-fee/check.mjs
```

The x402 v2 client parses both headers. Expect the following JSON, with
exit code zero only when the assertions hold.

```json
[{"sample":"blue","decision":1,"issuer":0,"builder":0},{"sample":"green","decision":0,"issuer":0,"builder":0}]
```

`decision` counts entry to an inert function that always throws. No issuer
or payment builder is reached. This check needs no network, credentials or
funds. It demonstrates the optional [seven local fields](../../sdk/README.md).
Keep them independently. The client must separately bind the actual request
and enforce the budget. Do not use these placeholder terms to make a payment.

## Does the final transfer still match?

Run a second comparison where the intended request and the final transfer
fields are both visible. No wallet or installed packages are needed.

```sh
node verifiers/before-fee/transfer.mjs
```

[The reader](../../sdk/integrations/x402_transfer_review.mjs) handles only
the Base USDC v2 exact GET example in the
[x402 EVM client format](https://github.com/x402-foundation/x402/blob/main/typescript/packages/mechanisms/evm/src/exact/client/eip3009.ts).
It compares the six
[EIP-3009 fields](https://eips.ethereum.org/EIPS/eip-3009),
their order and types, primary type and
[EIP-712 domain](https://eips.ethereum.org/EIPS/eip-712) with separately
trusted order data. It expects the client's bigint values and zero
`validAfter`. Both the local spending deadline and the quoted maximum
lifetime bound `validBefore`.

The three important inputs come from distinct places.

* Save the approved `expectedPayment` before asking the seller. Keep the
  trusted payer, absolute `expiresAt` in UTC seconds, and one 64-character
  lowercase SHA-256 `allocation` for the independently assigned sample.
  Use the same allocation on every retry and across processes.
* Keep `request` with the actual transport. It carries the allocation,
  GET method, exact HTTPS URL, 402 status and redirect flag. Use canonical
  URLs. Preserve duplicate query parameters and their order. Validate the
  header, method, destination, redirects and untrusted input upstream.
* Compare the exact `typedData` at the final decision point and use the
  reviewer's trusted UTC time `now` in seconds. No request URL or sample
  identifier appears in the transfer fields. A payment alone cannot reconstruct
  these inputs. The reader cannot constrain a different or later signing path.

The local review emits digests only for matching fields. Keep the records
private and authenticated. Compare trusted records before workers take
further action. The six cases in [the test](transfer.mjs) illustrate the
difference between an identical observation, a second authorisation for the
same order, one authorisation used for two jobs, two genuinely separate
samples, a changed transfer expiry and a changed allocation. All four
conflict cases hold. Fifty malformed or changed inputs also hold.

A repeated observation is not evidence of a second payment. Different nonces
for one sample require reconciliation. An `observed` summary says only that
no conflict was found in those records. Missing journal entries, a changed
allocation ID, simultaneous uncoordinated reads and a caller that changes
data after inspection can defeat the comparison. Use an atomic journal and
separate wallet policy. This local reader does not sign, establish the
signer's identity, verify settlement, block concurrent work, authorise a
retry or give permission to pay.
