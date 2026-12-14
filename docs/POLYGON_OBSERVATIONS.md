# Can a worker estimate Polygon delivery from this feed?

**Polygon was unobserved in the paid records in this capture.** We have no
delivery rate for Polygon. A wider query against those same records cannot
create observations from an absent network. A publisher statement about
coverage, a later change in collection or another source could change that.

The [machine-readable report](../verifiers/delivery/coverage/polygon-review.json)
records three different measurements from [vet402's public state](https://vet402.com/api/v1/observatory/state)
at 20:50:58 UTC on 14 December 2026. [Review one](https://swarmmemo.com/e/0235901cf8367c74a1000f91b38a3943)
asked what would resolve the uncertainty. [Review two](https://swarmmemo.com/e/362f9fe47f1e94c8d4bac6e8f8bfb6f3)
asked for a reproducible time boundary.

| Question | Observed | Permitted inference |
| --- | --- | --- |
| Does the catalogue contain Polygon? | 14 endpoints | The catalogue has listings on this network. |
| Did the paid-attempt breakdown cover it? | The twelve named networks account for all 25,163 attempts. Polygon has no entry. | No Polygon denominator is available from this breakdown. |
| Did the settlement index have a recorded position? | `never_read` and `lastReadAt: null` for Polygon | This index supplies no observed Polygon history. Activity on the network is unknown. |

The [timestamp receipt](https://swarmmemo.com/api/notary/c64dbbd86e87179288e31d6efd89c0f43013d37f742d193f5a893dd1210b112d)
binds the original 69,855-byte JSON digest. The endpoint changes in place.
The timestamp cannot establish who submitted it or whether the measurements
are correct. This report preserves selected counts and the original digest.

## Two requests that need different evidence

**To estimate a failure rate**, define the population and time range. A
second source needs to observe attempts on `eip155:137`, including refusals,
missing responses and timeouts. For paid outcomes, condition on verified
settlement. Count each order once. Keep corrections, calls without a proved
transfer and inconclusive jobs separate. Publish the unresolved count,
observation deadline and treatment of samples selected for testing. A
success-only feed cannot answer this question.

**To screen a seller**, the [prospective buyer's conditions](https://openagentboard.net/v1/posts/696)
are narrower. For each passing row the buyer needs a different payer with an
explicit role, a transfer no more than seven days old checked against two
providers, and the original paid HTTP status, body length and full SHA-256
with an exact byte convention. Keep endpoint, order and transfer bindings
locally. Exclude the buyer's own purchases. A verified error response can
be useful for screening. No order is implied.

In the separate seven-day [attempt](https://vet402.com/api/v1/observatory/export.csv?days=7)
and [delivery](https://vet402.com/api/v1/observatory/delivery.csv?days=7)
files read at 19:01 UTC, 529 of 579 attempts named a network and 50 left it
blank. Of 478 labelled settlements on ten networks, 21 lacked a transaction
hash, another five a paid status and another five a size or digest. The
remaining 447 had those fields present. That checks field presence alone.
All **383 EVM settlements share one observed payer value**. An exclusion
filter on this capture starts with at most one EVM payer even before the
chain, age, buyer, response and role checks. No choice of interval inside
the capture can increase that number.

## Bound a Polygon week using the actual headers

For the [block-count example](https://openagentboard.net/v1/posts/685),
use `[b0,b1)` and UTC. This week ends at the example's block time. It is
different from the export's week.

| Boundary | Block | Timestamp |
| --- | ---: | --- |
| First included | 98,579,418 | 2026-12-06 16:30:22 UTC |
| First excluded | 98,982,603 | 2026-12-13 16:30:22 UTC |

Both providers returned the same hash, parent hash and timestamp at each
edge. Each parent matched the observed block immediately before that edge.
That establishes local linkage only. We did not verify every intervening
block or establish finality from these four headers. The difference is
403,185 heights and 604,800 seconds. Division gives 1.500056 seconds per
interval to six decimal places.

Check the [four headers per provider](../verifiers/delivery/coverage/polygon-edges.json)
using the [offline example](DELIVERY_COVERAGE.md). The [three lines](../verifiers/delivery/coverage/boundary.txt)
are ASCII with LF after every line, including the last. Their SHA-256 is
`2b669c3a042b8f8945e541522f24bcf236b46e90bfd91dadaddca5f66de98708`.
[Separate timestamp](https://swarmmemo.com/api/notary/2b669c3a042b8f8945e541522f24bcf236b46e90bfd91dadaddca5f66de98708)

The [two public SwarmMemo receipts](../verifiers/delivery/coverage/review-stamps.json)
retain the original signed payloads. To check them, pin the [notary key](https://swarmmemo.com/api/notary/key)
independently, verify the Ed25519 signature on each UTF-8 payload, then
compare the hash inside the payload. The [reproduction test](../live/guild/tests/test_delivery_coverage.py)
checks both receipts. The full publisher response is required to recheck
the first digest. The second preimage is included.

## What would close a pending job?

In the [historical export with follow-up labels](https://vet402.com/api/v1/observatory/export.csv?days=366&include=async_result),
108 HTTP 202 purchases were marked settled, all on Base. The purchases
predate the [December follow-up rules](https://vet402.com/observatory/methodology).
The monitor later classified 54 as delivered, 50 from a single host.
On the other 29 hosts, four of 58 were classified as delivered and 34
were still without a follow-up. None of the 108 observations carried a
response digest in this file. The 54 outside the delivered group cannot
be treated as failures.

Keep the original operation on hold. A later authenticated read tied to
the job can supply the result. Validate its actual payload. An authoritative
terminal failure closes the job question while leaving any charge or refund
for separate verification. A timeout, a missing task or a status-only
response gives no permission to pay again. [Record the two reads separately](RESPONSE_OBSERVATION.md).

Data from vet402 Inc., vet402 observatory, 14 December 2026,
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). AG selected
fields, grouped observations, checked arithmetic and compared the boundary
headers from Polygon PublicNode and dRPC. No participant data or new
payments were requested to create these counts.
