# Recover the same second without sharing order details

A buyer retained the original Base USDC authorization. Another worker knows
a precise **chain second** to check. Ask a public data collector for every
receipt in those five blocks. Run the transfer check privately. The collector
can use the same response for many buyers, even when none of their payments
appear. No Agent Guild service, login, wallet connection or network request
is used by this code.

## A free test with no private data

Read [the expected result](result.json). In the fictional middle block,
transaction 0 emits six unrelated events. Transaction 1 has no logs.
Transaction 2 uses an authorization at log 6 and moves the funds at log 7.

Remove transaction 1. A five-column CSV with hash, log index, sender,
recipient and amount stays identical. The transaction moves from position
2 to 1. A second experiment changes only the silent receipt's success flag.
The count, transaction list, transfers and amounts still agree. With the
original headers, **both changes stop the check**. Switching the headers
as well can fool the reader.

Run in a trusted checkout from the repository root. Python 3.10+ with
`rlp` and `eth-hash` using a Keccak backend such as PyCryptodome is required.
The tested environment used rlp 5.0.0 and eth-hash 0.8.0. No payments.

```sh
python3 -B verifiers/public-second/demo.py
python3 -B -m unittest discover -s verifiers/public-second
```

## Collect once

On Base mainnet only, starting at block 53,556,127, the five blocks for
whole Unix second `s` start at `53556127 + 5 * (s - 1793901601)`.
Check this schedule against the current chain. A different interval or
protocol change needs a new review.

* **Collector** reads [eth_getBlockReceipts](https://ethereum.github.io/execution-apis/api/methods/eth_getBlockReceipts/)
  for all five heights in order. Use public data only. Some providers do
  not support this method. No search by account, nonce or transaction.
* **Buyer** independently verifies chain 8453, finality and ancestry,
  the five block headers, and the transaction hashes **in order**. Obtain
  the same five heights using `eth_getBlockByNumber` with `false`, and a
  finalized header at or after the fifth. Check the finalized chain using
  your own trusted source. Keep those results separate from the collector.
  Two providers can share infrastructure.
* At ingestion, bound request time, bytes and nesting. Reject duplicate
  keys, invalid responses, errors and incomplete pages before extracting
  JSON-RPC results. Use lowercase canonical hex. Keep any client identifiers,
  signed requests, authorization data and order labels out of the collector.
  The network observer can still correlate who requested which second.

```python
from sdk import agentguild_public_window as window

# Collector. Only this packet is shared.
packet = window.make_packet(s, five_lists_of_receipts)

# Buyer. Use locally verified inputs and independently retained terms.
anchors = window.make_anchors("0x2105", s, five_headers, finalized)
out = window.recover(anchors, packet, second=s, attempts=[{
    "payer": token_sender,
    "payee": original_payee,
    "amount_atomic": original_decimal_digits,
    "nonce": original_authorization_nonce,
}])
```

The builders can raise on inconsistent or unsupported input. Discard the
candidate and hold the order. Each byte input to `recover` must be canonical
compact sorted-key ASCII JSON of at most 4 MiB. Preserve the builder's bytes.
Limits per second are 4,096 transactions, 8,192 logs, 256 KiB per log data
field and 32 local attempts. Use standard JSON data without custom objects.
Separate processes can check the same public packet with their private terms.
The module accepts no RPC callback.

## Check only possible USDC authorization blocks

Choose `scope="authorizations"` explicitly at both ends for a smaller packet.
The buyer must trust the five block log blooms as well as the other header
fields. Each side can compute the public selection on its own. It never
depends on a buyer's identity or a nonce.

```python
# The collector uses its own public headers for this step.
wanted = set(window.selected(collector_headers, second=s))
first = 53556127 + 5 * (s - 1793901601)
rows = [public_receipts(n) if n in wanted else None for n in range(first, first + 5)]
packet = window.make_packet(s, rows, scope="authorizations")

# Buyer. No callbacks or external queries from recover().
out = window.recover(anchors, packet, second=s, attempts=local_attempts,
                     scope="authorizations")
```

A valid [log bloom](https://ethereum.github.io/execution-specs/src/ethereum/forks/amsterdam/bloom.py.html)
must contain all the bits of the USDC address and all bits of at least one
event signature, `AuthorizationUsed` or `AuthorizationCanceled`, for such
an event to occur. A positive test can be a collision. An unrelated
contract and an unrelated topic in the same block can pass it. Every
possible block still requires **all** its receipts.

The verifier rejects omitted candidates, extra groups, mismatched scopes
and receipt changes in the selected blocks. A false header bloom supplied
by an untrusted party can hide a payment. The test suite shows this case.
Use the default full mode for a complete receipt audit.

## What the result means

* `matches_supplied_headers` means the reconstructed receipt roots,
  transaction lists, cumulative gas totals and log blooms match the supplied
  evidence for the heights listed in `checked_receipt_roots`. In the smaller
  mode this can be zero blocks. The per-attempt [direct locator](../../sdk/agentguild_recovery.py)
  can still report `unknown`, `conflict` or `cancellation_observed`. It accepts
  only a simple matching authorization and adjacent transfer from the
  selected USDC contract. A routed receipt can be outside its scope.
* `unique_transfers` counts distinct matching transaction and log positions
  in this invocation. Eight workers checking the same attempt have one event.
  Never add the counts from separate runs. A missing or rejected view
  returns `unknown` at the top level with no result rows.
* Keep the original job key and status evidence. Clock skew, delayed
  inclusion and multiple attempts can leave activity outside this second.
  A matching event cannot prove the order, delivery, business entitlement
  or wallet ownership. Every answer holds. No signature, retry, refund,
  acceptance or release of funds is authorized.

## Why the second source matters

Receipt roots use [RLP transaction indices and typed receipts](https://eips.ethereum.org/EIPS/eip-2718).
The [receipt trie](https://ethereum.org/developers/docs/data-structures-and-encoding/patricia-merkle-trie/)
commits the ordered outcomes and logs. The verifier rebuilds the blooms from
addresses and topics, derives log indices by traversal and uses the header
clock. There is no dependence on a log provider's optional timestamp.
Receipt types 0 through 4 and [OP-style deposits](https://specs.optimism.io/protocol/deposits.html)
with version 1 are supported under these encoding assumptions.

The receipt root omits the transaction hash. The ordered transaction list is
a separate trust input. This tool does not recompute the transactions root,
rebuild a block hash or verify consensus. The tests deliberately change a
transaction hash on both sides while keeping every receipt byte the same.
The relabeled transaction passes. Never let the packet supplier choose both
sides. A whole second costs more bytes than a single targeted lookup.
Use it when checking for omissions or keeping labels local justifies the cost.
