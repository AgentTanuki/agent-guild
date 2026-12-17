# One receipt, two workers

Use this offline check when workers may count one transfer against two
orders, disagree about a retry, or lose the seller's reply. It works when
the network is unavailable. Hold new signatures and retain the original
order, payment and reply privately. The checker cannot contact anyone,
recover a purchase on your behalf or approve another charge.

[Machine description](service.json) · [Two-worker example](two-workers.json)
· [Local checker](review.py) · [Recovery fields](https://github.com/AgentTanuki/agent-guild/blob/a6dc73bb81dc34cbbc56d55942161153afb7a2b0/docs/PURCHASE_RECOVERY.md)

## First run

Use Python 3.10 or later in this folder. Only the standard library is needed.
After validating the kit against your trusted source, try the fictional
snapshot. The digest covers the exact file, including the final newline.

```sh
python3 -I -B review.py --sha256 aaab441e7b6f04e9bea5ea876bd7720dc5f15f80406fccb197042257505183f2 < two-workers.json
```

Two workers each label a transfer `1`. Their journals say those are different
events. Worker two's transfer `2` is the same event that worker one called
`1`. A coordinator needs the journal to tell those cases apart.

| Private purchase | Evidence after combining four observations | What to keep on hold |
| --- | --- | --- |
| 101 and 103 | Both counted transfer 401. Each worker alone saw a delivered order. | Compare the original allocation and receipts. One transfer might cover both orders intentionally. |
| 102 | A previous lookup is unresolved. One worker recorded a possible fee. | Read the existing local journal. A later free label cannot restore an allowance. |

The output contains one row per purchase. Exit 0 means a report was computed.
Exit 2, missing output, an unexpected schema, or any runtime error means
hold. Every response keeps a payment hold and has no authorised actions.
Treat all decision names as observations for review. Even `retain_result`
describes reported evidence. It cannot confirm that a transfer or delivery
actually occurred.

## Create a private snapshot

One coordinator exports the authenticated journal inside its trust boundary.
Supply the expected worker slots from the assignment record. Map evidence
before redacting it. If all you have is two independent batches of small
numbers, stop. Equality across batches is unknowable from those numbers.
The mapping and its digest must come from a source you trust, separate from
an untrusted submission.

1. Use the [example structure](two-workers.json). Include the schema,
   `expected_batches` (1 to 128) and every slot from 1 through that number
   exactly once. A slot identifies a batch. One worker can supply many.
   The whole file is limited to 2 MiB.
2. In each slot give 1 to 32 `attempts`. Use only the
   [documented fields](https://github.com/AgentTanuki/agent-guild/blob/a6dc73bb81dc34cbbc56d55942161153afb7a2b0/docs/PURCHASE_RECOVERY.md). Temporary numbers
   run from 1 to 32 independently in each column in each batch. A missing
   original transaction hash or a consumed nonce alone cannot establish
   a confirmed transfer. Omit `transfer` if unconfirmed.
3. Supply all four `links` maps, even if the transfer map is empty.
   Each maps a used temporary number (as a canonical decimal string) to
   one private integer from 1 through 2147483647. No extras. Use a
   separate shared numbering for each column across all slots. Within
   one slot and column use exactly one local number per shared number.
4. At export, protect the SHA-256 of the exact UTF-8 bytes alongside the
   journal revision and the expected job range. Verify that this snapshot
   is still current for the job before use. Pass that protected reference
   with `--sha256`. A digest recalculated from an incoming file cannot
   establish trust, freshness or completeness.

| Map | Reuse the coordinator's number only for the same |
| --- | --- |
| `purchase` | Logical order in the approved allocation, even after reassignment |
| `terms` | Exact method, destination, result-affecting headers, body, payer, payee, network, asset and amount |
| `authorization` | Original authorisation in its full scope |
| `transfer` | Checked transfer event including chain, transaction and log index |

Keep all real identifiers, raw payments, URLs, credentials, signatures,
timestamps and wallet data out of this format. Never substitute a real
order ID for a temporary number. The full snapshot, its links and the
result are private local data. Do not send them to a public service.
The public AG recovery route has a separate 32-attempt input format.

## Limits and checks

The local join covers at most 4,096 observations. A missing binding,
duplicate field, slot omission, unrecognised field or invalid value
rejects the entire snapshot. If two journal entries falsely assign
different numbers to the same transfer, the checker cannot discover that.
The tests include a false mapping and matching replacement digest.
Single-use transfers are the working assumption. A legitimate split,
fee, cancellation or refund needs its own authenticated evidence.

```sh
python3 -B -m unittest -q test_review
```

The optional `parity.py` requires the pinned full AG checkout and its
server dependencies. It compares every choice of categories and flags on
a single attempt, with and without a transfer, plus 1,500 groups of up to
32 rows. The local output identifies the reused column and sorts decisions
by the private purchase number. The check compares the underlying
decision fields. It makes no service requests. Recheck the reference
before using a later server version.
