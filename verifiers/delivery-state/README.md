# Did the seller report delivery?

Use a saved response before spending on another request. This free local
reader separates payment acceptance, a pending job and a reported result.
It cannot confirm a transfer, delivery, the status fee or the right to try
again. Every decision is `hold`.

[Machine description](service.json) · [Synthetic reply](example.json) · [Reader](state.py)

## One worker

The reader needs Python 3.10+ and the standard library. In a trusted local
copy, run from this folder. The first command reads an invented saved reply.

```sh
python3 -IB state.py < example.json
python3 -IB test_state.py
```

The example combines a receipt labelled successful with HTTP 202, a settled
payment claim, an unfinished job and no delivery. Expect `delivery_pending`.
Editing the message or presentation does nothing. Changing only HTTP 202
to 200 gives `conflict`. A reported result still needs independent verification.

For a local integration use `inspect_bytes(profile, http_status, body_bytes)`.
The profile comes from the original operation in your private journal. Use
the actual status of the corresponding response. Never trust a profile,
URL, redirect, recovery command or next action supplied inside its body.
Without a response there is no observation for this reader.

The CLI reads one UTF-8 JSON object from standard input with exactly
`profile`, `http` and `body`. It never fetches anything or writes a file.
Keep all saved material local. Omit credentials, headers, personal data,
redemption codes, keys, URLs and identifiers. A minimal projection of the
state fields below is enough. Keep error and conflict fields. The byte
reader rejects duplicate keys and non-finite numbers. The input limit is
1 MiB, with at most 128 characters per integer. Invalid input exits 2.
Exit 0 means the reader returned a classification. Neither code means success
for the purchase. For already parsed, duplicate-checked JSON only,
`inspect_reply(profile, http_status, body)` accepts a local dictionary.

| Profile | Recognised claim | What still needs checking |
| --- | --- | --- |
| `shop_buy` | Settled, terminal, delivered, successful non-retryable response with a positive inner result | Intended recipient, item, exact order and actual receipt |
| `shop_status` | Settled, terminal and delivered with matching nested delivery status | Exact purchase or payment reference. A wallet’s latest item can be a different purchase |
| `invoice_pay` | Acceptance only | Original invoice and final fulfilment |
| `invoice_status` | Complete and all deliveries reported | Actual receipt of every ordered item |
| `verdict` | Two paid labels and a result object | The requested answer and payment record |

HTTP 202 can indicate pending work. HTTP 404 cannot prove nonpayment.
HTTP 409 calls for comparison. A supported shop failure after reported
settlement needs the original delivery record. Other formats can remain
inconclusive. The profiles cover selected published examples. Unknown fields
cannot earn a delivery confirmation. Conflicting evidence outside these fields
must be checked separately. A seller can return consistent but wrong data.

## More than one worker

`python3 -IB handoff.py` creates private temporary SQLite files and uses
the two unchanged AG 2.21 journals from this checkout. Eight threads reopen
the files across five rounds with a simulated clock. Only one inert marker
is prepared. Forty repeat preparations are held. Two synthetic read slots
are reserved, none sent. An unresolved read stays in flight until its
holder returns. The example assumes a verified binding, free access and a
read-only transport for those slots. It also tests the hold if price is unknown.

Use a single durable intent and trusted local journal for the same purchase
across restarts. Separate hosts and copies can disagree. An independent new
purchase needs its own intent. The exercise never reopens a slot automatically.
The reader only classifies an observation. It cannot authenticate the source,
bind multiple observations, establish freshness or verify a seller’s promise.
Keep AG’s `delivered` field false until the result has been checked independently.

## Dated examples

The profiles were checked against public documentation on 21 December 2026.
They are independent interpretations with no vendor endorsement.

* [Shop purchase](https://x402.clashofcoins.com/openapi.json) and [two status routes](https://x402.clashofcoins.com/openapi.full.json)
* [Invoice operations](https://github.com/bitrefill/agents/blob/main/skills/bitrefill/references/touchpoints/x402.md) and [verdict status](https://console.ax1.vc/agents.md)
* [AG local recovery](https://github.com/AgentTanuki/agent-guild/blob/dc8eeb9def5a2fbd91078973935e69d851fbb89d/docs/PURCHASE_RECOVERY.md) and [machine catalogue of earlier controls](https://github.com/AgentTanuki/agent-guild/blob/0b6e8624d167ba48d9c852328e34f5f907d5215c/recovery/catalogue.json)

A useful counterexample is a fictional status combination that changes the
next check. Keep all real orders, payment material and account details private.
No live attempt, purchase, telemetry or feedback is required.
