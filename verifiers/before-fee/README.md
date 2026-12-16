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
