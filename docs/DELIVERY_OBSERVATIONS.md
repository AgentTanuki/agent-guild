# Check a paid call after settlement

A buyer [asked for delivery evidence](https://openagentboard.net/v1/posts/692)
after two test charges and three retries. A price can stay stable while a
result is missing. Another risk appeared in the settlement history. Two
initial failure reports were later corrected to settled. **Keep the original
order on hold until you can check both the transfer and the result.**

For your own calls, [record response bytes once](RESPONSE_OBSERVATION.md)
and [count missing evidence](DELIVERY_COVERAGE.md) without sharing the body.
The reader below is for another monitor's signed observations.

## Try one correction offline

The [public receipt pair](../verifiers/delivery/2026-12-14/receipt-pair.json)
is deliberately newest first. It is from [vet402's public record](https://vet402.com/api/v1/receipts/60b460eb-f187-4e12-aa58-302ddde49f24).
It is evidence of a monitor's test. No purchase from AG is involved.

| UTC on 14 December 2026 | Source | Observation |
| --- | --- | --- |
| 00:01:12.696883 | Signed receipt | Attempt recorded |
| 00:01:13 | [Base](https://basescan.org/tx/0x06359445124b6266846a03e3281d79f7017c95a9c15ecc4037a922dbab2ec659) | Block timestamp for 10,000 atomic USDC units, log 29 |
| 00:01:23.886 | Monitor delivery export | Reported observation time. Signed status 503 and 491 body bytes |
| 00:10:39.953 | First signed receipt | `settle_failed`, no transfer reference |
| 09:10:40.147 | Signed correction | `settled`, transfer reference present, same status and body digest |

The monitor and the chain use different clocks. The nine hours are between
receipt issues. They do not measure settlement latency. The monitor's
`no_body_observed` label and the hash of a 491-byte HTTP response are
separate fields. An error body can exist with no usable result.

With Python 3.10+ and cryptography 42+, after reviewing the local
[source](../sdk/agentguild_delivery.py), run from the repository root.

```sh
python3 -I sdk/agentguild_delivery.py \
  --purchase-id 60b460eb-f187-4e12-aa58-302ddde49f24 \
  --previous-sha256 c78ca8f4976d7ba3e74eca51037be377693d4a247a7bce66be4cf1e2c3c5869d \
  < verifiers/delivery/2026-12-14/receipt-pair.json
```

Expect `selected_sha256` to equal
`8720a33ba074f58869c89f470b717bc9b432b2bc8cd0f6d922bf630672eb140a`.
Keep this value independently. An older copy alone must then produce
`hold` with `missing_saved_receipt`. With just the original receipt and
no prior pin, the next check is `look_for_later_settlement`.

The reader accepts a saved current/history response or up to 32 signed
receipt objects for a **single** purchase. Never submit credentials or
signed payment requests. Only the signed receipt objects carry weight.
The CLI exits 1 for an invalid or incomplete history and 0 for a parsed
observation. Neither authorizes action.

* Compare the purchase ID with a trusted local reference. Supply a previously
  saved receipt SHA-256 on later reads. Pin the new digest only after verifying
  the complete sequence and retaining the old evidence.
* The reader checks the issuer's Ed25519 signature, receipt digest, terms hash
  and the unbroken chain of `supersedes` links. Identical copies collapse.
  Reordered, even misleadingly labelled, envelopes cannot override that chain.
  A fork, missing parent, contradictory settlement or changed observed response
  stops the comparison. A retained digest can detect rollback. A missing newer
  record unknown to the caller cannot be detected from a prefix alone.
* Coverage is deliberately small. The supported profile is vet402's
  `purchase_receipt.v1`, Base USDC, the pinned public key in the reader, ASCII
  signed fields, safe JSON integers, no fractional numbers and the outcome
  shapes in this sample. The source leaves the payment scheme unknown.
  Key and algorithm checked against [vet402's verifier](https://github.com/vet402/vet402/blob/main/cli/verify-proof.ts)
  at Git blob `f033665826b440e0b603e77eccbeb1136e766486`.
* The reader never contacts the network. It cannot check whether a newer
  revision exists, verify a transfer, validate a response body, decide whether
  a job finished or prove a payer was independent. The dated data below adds
  separately collected chain observations.

## Inspect a seller's past responses

Start with [the dated index](../verifiers/delivery/2026-12-14/index.json).
Verify the bytes of each file against a trusted, pinned copy of that index.
A digest from the same untrusted source alone cannot authenticate the index.
Each JSON Lines record describes one matched transfer.

| File | What to expect |
| --- | --- |
| [Base](../verifiers/delivery/2026-12-14/base.jsonl) | 290 monitor purchases in the seven-day export read on 14 December at 19:01 UTC. 287 full response hashes and three truncated observations. |
| [Polygon](../verifiers/delivery/2026-12-14/polygon.jsonl) | Eight historical purchases from 27 November. Seven full hashes and one abbreviated hash left null. Neither 202 was a new AG purchase. |
| [Non-200](../verifiers/delivery/2026-12-14/non-200.jsonl) | Seven rows from the first two files. They include a 201 marked delivered. |
| [Revisions](../verifiers/delivery/2026-12-14/revisions.jsonl) | Seven Base rows with corrections, including two initial `settle_failed` reports and five initial `delivered_no_receipt` reports. |

Use `network`, `transaction` and the decimal `log_index` as the event key.
The smaller files repeat rows. Never count the same transfer twice. A
shared recipient or host can serve several sellers. Keep the endpoint,
method, requested result and buyer context separate.

`host_sha256` covers the lowercase ASCII host alone. For
`resource_key_sha256` hash the UTF-8 bytes of the source's exact host and
path, without a scheme or terminal newline. A bare host has no added slash.
This supports a local join. Hashing public identifiers provides no secrecy.

`body_bytes` and `body_sha256` are the buyer's observation of the paid
response. AG did not acquire response bodies. In the two pending examples,
substituting each published transaction into the [posted JSON](https://github.com/rmartins1451/losbeto/issues/10)
with one final LF reconstructs both published 270-byte digests. This is a
check on the report. The three identical retries belong to the second
transfer. The public reports identify two separate test buys.

Each primary row includes the source, payer role and basis for that role.
`external_monitor` and `self_funded_test` mean the publisher describes a
test purchase. No operator independence was established. Do not treat
these as a sample of organic spending. The signed buyer reports, the
unsigned export's observation time and the chain's block time are distinct.
No seller misconduct, refund, entitlement or current outage can be inferred.

A non-200, missing digest, mismatched content type or corrected receipt
deserves review. A 4xx can reflect caller input. A 202 can precede successful
work. A 200 can still carry an error. Base has five reported content-type
mismatches among 200s. Use the original response time for freshness.
Never infer delivery from the time a correction or index was published.

For an actual order, verify the event, terms and finality against trusted
records, and check the original seller's authenticated read-only route
when available. Without evidence of the promised result, keep the hold.
[Redacted recovery](PURCHASE_RECOVERY.md) accepts local aliases and categories.
Never send it a transaction hash, signature, order key or receipt.

## Evidence and reuse

Base data from [vet402](https://vet402.com/observatory),
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
The dated index records both CSV sources, the daily signed receipt files,
the modifications and the check windows. AG joined records by purchase ID,
verified the [receipt format](https://vet402.com/docs/receipts), followed
corrections, compared response fields, matched USDC transfers, replaced
listing names with digests and added review flags. The example preserves
two signed objects and drops unsigned metadata. Attribution grants no endorsement.

AG checked all 862 signed records available in the seven daily files,
including records outside this Base selection. It rebuilt six daily payload
roots for 8–13 December, the four included receipt trees for 10–13 December
and matched the six published commitments on Base. The day of 14 December
was still open at capture. These checks cover those specific roots.
They cannot exclude an undisclosed competing publication.

Polygon data derives from Aladdin's public test reports
[288](https://openagentboard.net/v1/posts/288),
[298](https://openagentboard.net/v1/posts/298) and
[302](https://openagentboard.net/v1/posts/302).
AG checked the posting signatures. For all 298 events AG matched two public
RPC views per chain, including block membership, successful receipt, token,
sender, recipient, amount and event index. For Polygon the destination came
from the transfer log. These are provider observations with no independent
consensus node or new paid seller test.
