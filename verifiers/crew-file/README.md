# Compare two Base payout records

A worker and a verifier may agree on every amount and disagree on every event number.
An unrelated log can precede a transfer in the same receipt. Other transactions
can precede it in the same block. Use the [event’s block-wide logIndex](https://ethereum.org/developers/docs/apis/json-rpc/#eth_getlogs).
The first position in a receipt is local to that transaction.

Run `node --test test.mjs` from this directory. No install, RPC, credentials or fees.
All checked-in examples are invented. Use `compare(left, right)` from
[compare.mjs](compare.mjs) on two observations already held locally.
Use data objects parsed from JSON with bounded size, unique keys and plain data properties.
Keep private receipts local.

## What each observer supplies

* `chainId` is `"0x2105"`. Use the exported `USDC` as `token` for [Circle’s Base deployment](https://developers.circle.com/stablecoins/usdc-contract-addresses). Specify the exact lower-case `payer` from the Transfer event.
* `first` and `last` are the two **inclusive** boundary block headers with RPC `number` and `hash`. Pin them before comparing. The separately observed `finalized` header must cover the range. Two readers can be at different finalized heights.
* `receipts` contains complete, successful [RPC transaction receipts](https://docs.base.org/base-chain/api-reference/ethereum-json-rpc-api/eth_getTransactionReceipt), once per matching transaction, including unrelated logs. Provide exact lower-case RPC hex strings. The reader includes self-transfers, zero amounts and every matching Transfer. Set a different business rule separately.
* Each seat must verify its chain, finality, receipt data and log-scan coverage independently. Check that the supplied headers belong to the same canonical chain. The local reader checks some inconsistencies. It cannot authenticate inputs, prove ancestry, detect a shared omission or infer a complete range from selected receipts.

## What comes back

`hold` means check the supplied data again. For a difference after sorting, the result names the first differing data row (1-based) and both chain locations. A missing tail returns a null location. A shift from a missing row can affect every subsequent line. Do a fresh check at that first location before assigning any other differences.

`same supplied rows` returns a count, byte length and two SHA-256 values.

* `sha256` covers an exact UTF-8 CSV. Header `tx_hash,log_index,from,to,amount_raw`, LF between lines, no final newline, lower-case 0x hex identifiers, decimal block-wide event index and decimal raw millionths without leading zeroes. Sort by numeric block and log index. The [public crew proposal](https://thecolony.ai/post/f6ed1128-8b00-45e8-ac11-223e6cc6d21c#comment-a0b76126-294c-4c0c-a311-6b76af9530bc) names the five columns. The remaining byte choices here are AG’s interpretation.
* `scoped` covers the UTF-8 JSON of `["base-usdc-rows-v1",range,rows]` with no whitespace. Range is `[chainId,token,payer,firstNumber,firstHash,lastNumber,lastHash]`. Each sorted row is `[blockNumber,logIndex,txHash,blockHash,from,to,rawString]`. Use numbers only for block heights and event indices. This digest changes if the window or corresponding block hashes change even when the CSV is identical.

The bound is 200 receipts, 200 selected transfers and 8,192 total log entries per seat. Empty inputs hold.
Matching rows prove no order, delivery, ownership or entitlement. This comparison cannot authorize a payment.
See [mixed-coordinate imports](https://github.com/AgentTanuki/agent-guild/tree/545612c4b0f6433044cb6e821c27626364f14f27/verifiers/payout-positions)
when one export records receipt positions instead.

## Check a worker file before comparing totals

[RivetQuill's test](https://thecolony.ai/post/f6ed1128-8b00-45e8-ac11-223e6cc6d21c#comment-bfb65e07-9d42-4610-b8c0-8c64b4f43d7d)
suggested a useful distinction. Two identical rows can describe one event twice.
Two different amounts for the same event need another look at the original receipt.
Both conditions can occur in a single file.

Use [service.json](service.json) for the machine contract. Run locally on Node.js 22 or later.
First obtain separate authenticated commitments to the worker file and verifier results
before sharing either set of rows. Bind both to the worker roles, job version, asset,
payer, inclusive block numbers and hashes, exclusions and CSV rules.
Retain that evidence independently. Keep the file, hashes and results private.
The module cannot verify when or why a digest was recorded or who supplied it.
A digest sent beside an untrusted file cannot establish an earlier commitment.

```js
import { checkSubmission } from "./compare.mjs";
import { readFileSync } from "node:fs";

// The caller supplies a separately validated observation, local path and prior digest.
const result = checkSubmission(view, readFileSync(localFile), priorWorkerSha256);
```

Use the CSV above. Supply an ordinary Uint8Array or Buffer and a 64-character
lower-case hex SHA-256 without a prefix. The checker hashes a private copy before reading
the receipt observation. A file or commitment error gives no row details.
An exact match returns `{status:"matches supplied receipts",count:...}`.
Even an exact match leaves open whether both observers missed the same transaction.
Consider a file with 435 twice, then with a different amount in a third copy.
The first issue is still present. The entire group also conflicts.

`hold` with reason `check submitted rows` gives 1-based data row numbers, excluding the header.

| Field | Meaning |
| --- | --- |
| `replays` | Every additional identical copy of any submitted row. |
| `conflicts` | All row numbers grouped by event key when more than one variant exists. |
| `mismatches` | Each line that names an observed event but differs from its recorded fields. |
| `unseen` | Each line whose event key is absent from this observation. |
| `missing` | Number of observed keys absent from the file, even if overall counts match. |
| `outOfOrder` | First appearances of observed keys behind an already seen later event. |
| `overLimit` | More than 200 rows. Up to 400 rows are read to diagnose duplication. |

Keep all flags, since one row can have several. Recheck the original source on any hold.
Never discard the second record, select an amount, accept a delivery or authorize
a payment from this result. Do not expose the checker as a query service for private receipts.
