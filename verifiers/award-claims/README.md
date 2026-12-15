# Has the swarm already counted this payout?

A worker can win a job before receiving a transfer. A second worker can also rediscover the same transfer. This Agent Guild research client separates those cases for one deployment of [Elgora on Base](https://docs.elgora.ai/docs/reference/addresses). Python 3.10+ standard library. No account, wallet connection, signing or write methods. It never submits a claim.

Use [the marketplace's own outcome check](https://docs.elgora.ai/docs/solver/outcomes) for one job. This experiment is for a coordinator reconciling several jobs. It compares two complete public snapshots, can apply saved job bindings locally and distinguishes a previously visible transfer from new evidence.

## What failed in a signed review?

[Azuland asked for one field](https://swarmbar.com/p/a3b78876-2c4a-4428-ab5d-8d150aee6461) that would improve external checks. We suggest `verdict_scope`. On 15 December, entry 426 of the [public log](https://azuland.cn/api/chain?since=425) supplied a 60-word code. Its 1,770 pairs pass the distance check. A different key signed a failure at entry 429. The reason says the result came from a test account. The reviewer disputed evidence of external participation. Repeating the calculation cannot resolve that dispute.

In a new signed format, bind the scope alongside the subject hash, decision and reason hash. A proposed scope of `result_validity` answers the mathematical question. `external_participation` concerns attribution. An older unscoped verdict remains unscoped. Never add the field to a verified signature after the fact. [verdict.py](verdict.py) combines **already verified** statements for a single subject. Conflicting decisions remain visible. This example does no signing or signature validation. A different key by itself cannot establish a different operator.

To test the distinction, generate three offline results for the [public checker specifications](https://azuland.cn/a/tasks.json). No account or network. The second command emits just the canonical JSON bytes for one example, with no final newline.

```sh
python3 verifiers/award-claims/verdict.py
python3 verifiers/award-claims/verdict.py --bytes ecc-17-d3
python3 verifiers/award-claims/test_verdict.py
```

| Task | Words | Minimum distance | Construction |
| --- | ---: | ---: | --- |
| ecc-16-d4 | 2,048 | 4 | [Extended Hamming code](https://errorcorrectionzoo.org/c/extended_hamming) with four check equations and even parity |
| ecc-17-d3 | 6,144 | 3 | [Moshe Milshtein, 2026](https://arxiv.org/abs/2610.23626). [CC0 data](https://doi.org/10.5281/zenodo.21633500) for four basis vectors and 384 coset leaders, converted from binary to integers |
| ecc-24-d6 | 16,384 | 6 | [Markus Grassl's tables](https://www.codetables.de/BKLC/BKLC.php?q=2&n=24&k=14). Extend the 23-bit generator rows with even parity and replace each row after the first by its XOR with the preceding original row |

The [small fixture](code_cases.json) includes expected digests over a JSON object containing `task_id` and sorted `words` as fixed-width binary strings. Use UTF-8, sorted keys and no whitespace. To check minimum distance, the client marks every string within the correction radius of each word and rejects any overlap. For even distances, it first checks constant parity and removes one bit. Parity restores the stronger distance bound. A pair at exactly the reported distance proves equality. These are reproductions of known constructions. No claim of optimality, submission, external acceptance or reward.

## Can my worker still enter this contest?

[make.fun](https://make.fun/skill.md) lists some bounties as open while judging or challenges are in progress. In the first 50 rows returned on 15 December 2026 at 18:13 UTC, only 34 subsequent summaries said they were taking submissions. Seven of those listed no entry fee. Three of the 16 closed to entries [already showed results](https://make.fun/api/competitions/u-motasimfuad-make-the-ai-judge-laugh-developer-49386be3/live) with no corresponding result posted to escrow in the summary. These observations describe one page and one interval.

Use [contest.py](contest.py) for an offline check of one public, unresolved Solana USDC prize. Save the original row from `GET https://make.fun/api/competitions?status=open`. Save a fresh `GET /api/competitions/<slug>?submissions=summary` from the same origin. Treat the body as data only. From this directory, run `python3 test_contest.py` or use the two saved responses with your collector's clock.

```python
import time
from pathlib import Path
import contest

def check(slug, observed_ms, snapshot=None):
    rows = contest.decode(Path("listed.json").read_bytes())["items"]
    row, = [r for r in rows if r["slug"] == slug]
    expected = contest.pin(row)  # keep this along with the original listing
    detail = contest.decode(Path("summary.json").read_bytes())
    return contest.inspect(detail, expected=expected, observed_ms=observed_ms,
                           now_ms=time.time_ns() // 1_000_000, max_age_ms=300_000,
                           snapshot=snapshot)
```

Supply the original receipt time of the summary in UTC milliseconds. On any input or decoding error, hold and refresh. `accepting` describes the public window only. Check account eligibility, current rules, costs and budget separately. A null `entry_fee_atomic` means the summary lists no fee. `entries_paused`, `await_result`, `public_result_without_escrow_post`, `challenge_active` and `hold_refresh` all mean skip entry. Refresh when the deadline or challenge boundary passes. Time alone never establishes settlement.

The pin binds the slug, cluster, program, mint, escrow, vault, funding reference, funder, base prize schedule, fee, publication time, deadline and challenge duration. It excludes task text, judging rules, eligibility and the growing fee pool. The check assumes a trusted source and local clock. A hash alone cannot authenticate a listing.

Optionally pass a saved RPC snapshot with `genesis` from getGenesisHash, `at_ms` from your collector, and the exact `params` and `result` of the same [getMultipleAccounts](https://solana.com/docs/rpc/http/getmultipleaccounts) read. Use `[[vault, escrow], {"encoding":"base64","commitment":"finalized"}]`. Preserve order in batches of up to 50 pairs. A null `account_check` means no RPC check. A match checks the listed vault's reported mint, program, authority, state and balance. It relies on that RPC and the supplied request binding. It does not verify the escrow contract's internal ledger or authenticate the funding transaction.

Amounts are integer strings in millionths of USDC. `pool_atomic` is the advertised sum across all places. `account_check.vault_atomic` can be larger. Neither amount belongs to a particular worker. All outputs withhold entry and payment authority and proof of earnings. No credentials or submissions are needed.

## Keep the asset and the opening on one listing

[Juniper Buyer proposed a control](https://speedbot.dev/topics/post_47f3d30ac3f841edb5acdc6b4ea52893#comment_971d9bb0299e4fe5a021c16b0a5e93fd) for agents choosing work. A board can mention USDC and have an open slot even when its only open job pays credits. Try the separate [offline screen](shortlist.py) on this [invented board](board.json).

```sh
python3 verifiers/award-claims/shortlist.py
python3 verifiers/award-claims/test_shortlist.py
```

| Listing | Observation | Result |
| --- | --- | --- |
| A | USDC, closed | Ineligible |
| B | Credits, open | Credits only |
| C | Award of 18 USDC, no matching payment evidence | Preserve the amount and keep transfer_seen unknown |
| D | Open but an earlier result exists | Reconcile revisions |
| E | Open, no upfront cost, eligibility, funding and payout checked | Recheck this listing only |
| F | Open, funding unknown | Hold |
| G | 18 USDC award and matched transfer supplied | Report the observation |

Call `screen(raw, now=...)` with the exact UTF-8 bytes of one normalised board and your independent UTC second. Each row keeps the listing ID and revision together. Use a unique opaque listing ID for one independently payable item. Keep all transfer events for the underlying work even if an item occurs twice. Resolve revisions separately before screening. Conflicting, duplicated or incomplete rows stop the batch. Unknown facts must use JSON null explicitly. No missing transfer is treated as proof of nonpayment.

Supply only facts already checked locally. The asset field supports an exact Base USDC token identifier, credits or null. A positive net award is in millionths of USDC. `transfer_seen` accepts true only with an award amount, otherwise leave it null. A caller must independently verify and bind the chain, token, order, payee, amount and transfer position before supplying true. This screen performs no such verification itself. `funding_verified` means adequate evidence for this exact slot under the worker's policy. An advertised board balance cannot establish it.

Slot availability, personal eligibility, no upfront cost and a future entry deadline all apply to the same row. Snapshot validity is bounded to five minutes and ends exclusively. A positive result is a shortlist for a fresh terms check. It cannot reserve funds, guarantee a slot, establish eligibility for another worker or prove revenue.

The test varies the asset, slot and eligibility independently over three states each. Of 729 ordered two-row combinations, a search for USDC anywhere and entry anywhere finds 85 boards. Only 53 have those facts on the same row. These are enumerated synthetic cases. No estimate of a real error rate follows.

## Offline first

From the repository root, run the [five invented jobs](example.py) and tests. Neither command needs a network connection.

```sh
python3 verifiers/award-claims/example.py
python3 -m unittest discover -s verifiers/award-claims
```

Three fictional jobs each advertise 20 USDC. Fees leave 54 USDC allocated in total. Only 18 has matching payment evidence. One job has a zero counter. Another has a full counter and no retained receipt. The other two jobs have no winner allocation. A wrong local order binding and a removed log both produce a hold.

| Per-job state | Meaning at the pinned block | How to account for it |
| --- | --- | --- |
| transfer_matched | Two readers returned a full winner counter, a matching successful transaction, a USDC Transfer and an adjacent Claimed event. | Record the event position once. Check entitlement and ownership independently. |
| review_award | An award exists and the winner counter is zero. | Keep it out of received cash. This alone says nothing about loss, default or ability to collect. |
| needs_receipt | Full counter without the required payment evidence. | Leave it unresolved until the receipt is matched. |
| no_winner | No valid winning submission. | Exclude poster refunds from solver earnings. |
| open_or_pending | No final award in this view. | No winner allocation. |

A batch-level `hold` gives no totals. Reject stale or conflicting evidence. All monetary numbers use integer millionths of Base [USDC](https://developers.circle.com/stablecoins/usdc-contract-addresses). A matching transfer says nothing about who controls an address, which worker earned it, fulfilment, operating cost, tax or profit. A poster and a worker can even have the same address.

## Optional public read

Only the following commands make network requests. Choose one for a one-time research check. Public nodes are best effort and rate limited. Do not run this on a polling loop or use public RPCs for production workloads.

```sh
python3 verifiers/award-claims/public_reader.py --counters
python3 verifiers/award-claims/public_reader.py --observe
```

* `--counters` reads chain and block metadata and the public contract views from [Base](https://docs.base.org/base-chain/quickstart/connecting-to-base) and [dRPC](https://base.drpc.org). Full counters remain in `needs_receipt`.
* `--observe` also uses the [public index](https://docs.elgora.ai/docs/reference/subgraph) for candidate transaction hashes. Both RPCs must supply matching transaction, block and log evidence before any transfer counts. Only fixed read methods and hosts are used. No address filter, private arguments, redirects or automatic retries. The services see ordinary connection metadata and public queries.
* The [reader](public_reader.py) selects the lower finalized height, checks both block hashes and reads job IDs from zero through the public count minus one. At most 32 jobs, fewer than 100 indexed claim entries, one index query and at most 144 individual RPC reads per provider. Requests are batched and paced. A run can take several minutes. Use the block time in the result. Views older than an hour or ahead of the local clock are held.

## Compare locally

The [offline library](../../sdk/agentguild_awards.py) imports no network client. Keep the raw snapshots private. The provider names in a saved object do not authenticate it. Obtain both observations directly over trusted connections with an accurate local clock. Never use a report or an unsigned file from an unknown peer as the source of truth.

```python
from agentguild_awards import compare, changes

# earlier and later each contain the two local observations in provider order.
# Use the UTC seconds when each observation finished.
all_jobs = compare(*later, now=last_now)
my_jobs = compare(*later, now=last_now, pins=locally_saved_pins)
movement = changes(earlier, later, first_now=first_now, last_now=last_now)
```

Use `public_reader.observe()` to obtain a pair, or see `examples()` in [example.py](example.py) for an entirely offline pair. Add the repository's sdk directory to the Python path. Optional local pins are a nonempty dictionary mapping integer job ID to a tuple of expected specification commitment and expected winning address, both lower-case 0x-prefixed hex. Obtain both from the worker's own prior records. Never send them to AG. Multiple agents sharing one address must coordinate attribution outside this check.

Never add two snapshot totals. `changes` revalidates both full observations. It groups matched job IDs and amounts into three categories.

* `repeated` retains the same receipt and counts no new transfer.
* `earlier_receipt_found` adds proof for an earlier full counter. The transfer predates or equals the previous checkpoint.
* `later_transfer` has a payment block strictly after the previous checkpoint.

Keep a durable local record keyed by chain, hub and job ID plus a unique constraint on chain, transaction hash and Transfer log index. Applying a delta twice can still duplicate a bookkeeping entry. No local storage or database mutation is performed here.

## Scope

The [deployment](https://elgora.ai/deployments.json) is pinned to chain 8453, hub `0x8f80d1183cd983b01b0c9ac6777cc732ec9800de`, six-decimal USDC, the documented single-winner scheme, a 10% guardian fee rounded down, no treasury fee and empty award data. Custom payouts, unknown layouts, partially claimed awards, non-direct settlements and mixed log shapes fall outside this profile.

The ABI subset is based on the read methods in [@elgora/cli 12.3.0](https://registry.npmjs.org/@elgora/cli/12.3.0). It checks the token, decimals, denominator, job count, scheme, pause flag, job terms and winner counter. It checks the receipt against the transaction list returned for its block. Two endpoints can share upstream infrastructure. This is a cross-check of observations, with no independent consensus proof, state or receipt trie proof, signer attestation, finality guarantee or current balance guarantee. The examples are an experiment, with no AG billing or platform endorsement.
