# One sample or another purchase?

A shipping agent commissions one reading of harbour traffic. The service
returns a payment request. The response disappears and eight workers obtain
different request IDs for the same reading. Later the task calls for one
more reading of exactly the same URL. Which calls belong together?

Run from the repository root with Python 3.10 or newer.

```sh
python3 -B verifiers/purchase-slots/example.py
python3 -B -m unittest discover -s verifiers/purchase-slots
```

| What the journal uses | Eight concurrent requests | Restart, same reading | Second scheduled reading |
| --- | ---: | ---: | ---: |
| A different ID per attempt | 8 | 1 | 1 |
| One key per approved sample | 1 | 0 | 1 |

The numbers are calls to a **fictional** constructor. Nothing was signed,
sent, charged or saved as a real credential. The example discards mock data.

## Bind the intended purchase

Use [one allocation](../../sdk/agentguild_purchase_slots.py) for fixed Base
USDC quotes. Before accepting seller input the authorized coordinator assigns
a stable principal, task, requirement and sample number. Hash each identifier
independently. Keep those IDs when replacing workers, changing routes,
restarting or renewing a quote. Only the coordinator may assign a new sample.
Neither an HTTP error nor a replacement payment request creates one.

1. The coordinator independently authenticates the offer, checks all-in spend
   and records the exact allowed request and terms by SHA-256, raw integer
   millionths as a string and an exclusive UTC expiry. Bind the asset, seller,
   network, recipient, amount, fees and fulfillment scope inside those bytes.
   Reserve the entire allocation against the real budget separately. Provision
   [one purchase journal](../../sdk/agentguild_purchase.py) once and protect it
   from rollback. Pin the allocation digest with its authority outside the file.
2. Supply the current trusted digest, original journal identity, assigned sample
   and exact request and terms to `bind`. Derive the amount from validated terms.
   Supply a hard UTC completion bound including delay and add clock uncertainty.
   Unsupported variable charges, incomplete fees or unknown time bounds must
   hold. The helper only compares values. It cannot parse a seller's quote or
   verify that the amount and clock you provide are genuine.
3. If all checks pass, use the tuple with that journal's `prepare`. Revalidate
   authority, expiry and available money at the actual signing boundary. The
   constructor must never transmit. Persist the result in a real private vault.
   Every worker must use this same path. A claim survives a crash, including one
   before the first constructor call. Keep the order on hold pending recovery.
4. A changed request, fee or digest holds. A replacement agreement must account
   for earlier reservations. Even if separately approved, a new quote for the
   same sample gets the original key. A finished sample stays closed.

The journal handles one trusted host. Independent copies, reset allocations,
an uncontrolled signer or two different requirement IDs for equivalent work
defeat the guarantee. No semantic matching, refund or automatic retry is
attempted. This is an experiment. It provides no authority to spend.
