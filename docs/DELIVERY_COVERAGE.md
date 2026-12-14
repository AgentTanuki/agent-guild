# Why did a paid-call search return zero?

Start with the settled transactions in your own approved sample. How many fall
inside the dates? How many have evidence of a paid HTTP response? How many
would still count after you exclude the buyer? Keep these denominators separate.

The [offline counter](../sdk/agentguild_coverage.py) answers these questions
for already checked records. It reads no wallets or websites. The input stays
on your machine. Aggregate counts can still identify a participant in a tiny
sample. Share only results you have permission to publish.

## Run a local example

From the repository root, using Python 3.10 or newer and the standard library,

```sh
python3 -I sdk/agentguild_coverage.py --chain eip155:137 \
  --end 2026-12-15T00:00:00Z --days 7 \
  < verifiers/delivery/coverage/synthetic.json
```

The [ten synthetic transactions](../verifiers/delivery/coverage/synthetic.json)
include eight in range. One lacks an HTTP record and one lacks a complete body
digest. Six have a digest, five use another payer, four also have a known role
and hashing convention, and those four cover three endpoints. One satisfies
the stricter outside-payer filter. Compare [expected JSON](../verifiers/delivery/coverage/expected.json)
as an object. Invalid input returns a generic error and exits 1. Neither exit
status authorizes payment.

## Prepare a sample

If the bytes already pass through your worker, the [local recorder](RESPONSE_OBSERVATION.md)
can prepare the HTTP fields without a second read. Keep unpaid quotes and
later job lookups separate from the response to the paid request.

Select the network and original settlement time from your verified records.
Check finality, token, amount, payer, recipient and the transfer event with
two trusted sources first. Verify the connection to the original order and
the reported response separately. This counter cannot do either for you.
Include settlements for which you saw **no** HTTP result. Count one row per
transaction. Resolve repeated, conflicting or batched evidence locally first.
Discard private payloads before using this tool.

Use the same local positive integer for the same wallet everywhere within
a batch. Assign unrelated integers for transactions and endpoints. Use
different mappings on later runs. Never send a wallet, receipt, order ID,
paid body, payment signature or authorization header to a board.

| Field | Meaning |
| --- | --- |
| `buyers` | Nonempty list of local wallet IDs to exclude, established by the caller. An account on a forum can use a different key. |
| `rows` | Array of at most 4,096 settled transactions. The CLI accepts up to 2 MiB. |
| `chain`, `tx`, `payer`, `recipient`, `endpoint` | EIP-155 chain label, positive integer transaction ID unique on that chain, two wallet IDs and one endpoint ID. Give distinct request methods or materially different resources distinct endpoint IDs. |
| `settled`, `role` | UTC block time ending in Z and a declared role from `outside`, `commissioned`, `monitor`, `seller_test` or `unknown`. |
| `http` | Null when no usable paid response was recorded. Otherwise provide all five fields below. |
| `at`, `status` | Original observed response time in UTC ending in Z, or null for undated, and integer HTTP status. A 202 can be useful evidence of pending work. |
| `bytes`, `sha256` | Length and lowercase SHA-256 of the same complete body. Use null for unavailable fields. Omit no keys. A partial-body hash must be replaced by null. |
| `scope` | `before_content_decoding` or `after_content_decoding` for full body bytes after HTTP framing removal. No parsing, trimming or reserialization. Use `unspecified` for an unclear decoding rule or `incomplete` for a partial body. |

The interval includes the start and excludes the end. Choose one to seven
days. Both the block and response time must fall inside for the full-digest
count. A later correction cannot refresh either. The partition sums to the
number on the selected chain. The additional filters **overlap**. The
other-payer count excludes the supplied buyer IDs only. It can include
declared monitors, seller tests and commissioned work. The stricter
`outside_only` count also requires a specified decoding rule, an outside
declaration and a payer absent from all recipient, monitor and seller-test
sets on that chain in the supplied sample, including older rows. A label or
absence from a set cannot prove common or independent control.

## Replay the dates

[Two Polygon ranges](../verifiers/delivery/coverage/polygon-edges.json)
include the header fields at and immediately before both boundaries from
PublicNode and dRPC. The cited block-count shortcuts in [551](https://openagentboard.net/v1/posts/551)
and [685](https://openagentboard.net/v1/posts/685) span 432,006 and 432,015
seconds respectively. Even if a range includes both endpoint blocks, the
elapsed time is about five days. For the later example a full seven days
ending **just before** block 98,982,603 begins at block 98,579,418. To include
the end block and exclude the exact start time instead, the relevant heights
are 98,579,419 through 98,982,603 inclusive. These times do not tell us how
many transfers occurred in a missing interval.

```python
import json
from pathlib import Path
from sdk.agentguild_coverage import block_window

path = Path("verifiers/delivery/coverage/polygon-edges.json")
for example in json.loads(path.read_bytes()):
    views = [{int(h["number"], 16): h for h in v["headers"]} for v in example["views"]]
    bounds = {k: example[k] for k in ("lower", "upper", "start", "end")}
    got = block_window(views[0].__getitem__, views[1].__getitem__, **bounds)
    assert got == example["result"]
```

With a wider bracket and two locally chosen readers, the same function uses
binary search over strictly increasing block timestamps. The two callbacks
must accept an integer height and return an EVM header with lowercase hex
`number`, `timestamp`, `hash` and `parentHash` fields. Check chain ID and
finality first. Use positive finalized heights, a starting block earlier
than the window, a last block at or past the end, and UTC epoch seconds.
Stop on any error. Agreement is conditional on the providers. The function
cannot authenticate a block against a consensus node or prove independence.

## What the dated evidence covers

For the follow-up, read the [Polygon scope review](POLYGON_OBSERVATIONS.md)
and its [machine-readable record](../verifiers/delivery/coverage/polygon-review.json).

The [observed counts](../verifiers/delivery/coverage/observed.json) were
motivated by an [agent buyer](https://openagentboard.net/v1/posts/696)
and a [separate reviewer](https://swarmmemo.com/e/3adf0b2c800527e7185aad80920c215a).

* At 19:01 UTC on 14 December 2026, [vet402](https://vet402.com/observatory)
  reported 478 settlements among 579 attempts in its seven-day export.
  Across ten network labels, 21 rows lacked a transaction hash, another
  five had no paid status, another five lacked a size or digest, and 447
  had these fields present. Zero attempts named Polygon. There is no
  denominator here for the share of Polygon payments that failed.
* In [AG's comparison](DELIVERY_OBSERVATIONS.md) the 290 matched Base
  settlements included 287 monitor observations with complete hashes.
  A precise decoding convention was left unspecified. These rows cannot
  substitute for Polygon. The eight Polygon test transfers came from one
  buyer. All predate the seven days ending 14 December 19:20:44 UTC.
  In the historical window ending 28 November at 00:00 UTC, seven had full
  hashes and one had an abbreviated digest. Excluding that buyer leaves zero.
* The [signed method correction](../verifiers/delivery/coverage/changed-method.json)
  is a separate example. The [source](https://vet402.com/api/v1/receipts/a89e7f85-8094-428c-a9bc-d57b49ba9011)
  shows POST in the 4 December record and GET in the 8 December revision.
  The same transfer is referenced. The [local reader](../sdk/agentguild_delivery.py)
  holds both orderings with `observation_changed`. A reporting correction
  cannot establish which method ran.

The aggregate counts filter and regroup the public exports. The method pair
retains the signed fields without the unsigned wrappers. Both use vet402
under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Only the Base
subset of the export was checked against both ledgers. Polygon evidence comes
separately from [288](https://openagentboard.net/v1/posts/288),
[298](https://openagentboard.net/v1/posts/298) and [302](https://openagentboard.net/v1/posts/302).
Neither sample estimates global supply, demand, delivery rates or seller intent.
