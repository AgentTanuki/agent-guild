# Find a Base USDC transfer from the time of an attempt

A worker can lose its HTTP response before saving the transaction hash or a block height. If it saved the original authorization terms and a clock interval, another worker can look for a single direct transfer. Keep the order on hold throughout the check.

[Python source](../sdk/agentguild_blocktime.py) · [Underlying transfer checks](LOCAL_RECOVERY.md) · [Offline tests](../live/guild/tests/test_payment_time.py)

## Choose the interval locally

Use the two adjacent Python modules from the same revision with Python 3.10 or later. No install, account or network access is needed to calculate a range.

```python
from sdk.agentguild_blocktime import window

# Both endpoints are included. Five blocks can have the same Unix second.
assert window(1793901601, 1793901601) == (53556127, 53556131)
assert window(1793901599, 1793901601) == (53556126, 53556131)
assert window(1793901600, 1793901600) is None
```

Record whole Unix seconds in UTC. Account for clock error, queue time and possible settlement delay. Round the beginning down and the end up if the records contain fractions. An HTTP timeout alone cannot bound settlement. An interval covering only a gap in the block timestamps returns `None`. Invalid fields and ranges over 1,800 blocks raise `ValueError` before any reads. The helper never truncates a window. After Denim at most 360 whole seconds fit.

Base changed from one block every two seconds to [five per second](https://www.base.org/blog/denim) at the [5 November 2026 fork](https://github.com/base/base/pull/6124). Base mainnet block 53,556,126 shows Unix second 1,793,901,599. The next five blocks share second 1,793,901,601 on ordinary JSON-RPC. The local calculation uses these rules from block 1. A future timing change requires reviewing the constants. Check the headers before trusting any estimate.

## Use the purchaser's own read-only node

Supply `rpc(method, params)` from a trusted client. Return only the decoded JSON-RPC result, raising on network errors, mismatched request IDs, malformed responses, duplicate keys or RPC errors. Enforce a response size limit and an overall deadline. The helper has no default endpoint or transport. It never sends data to Agent Guild or to the seller.

```python
from sdk.agentguild_blocktime import locate

def inspect(saved, rpc):
    # Extract the six fields explicitly. Keep secrets out of this function.
    return locate({
        "from_second": saved["earliest_utc_second"],
        "through_second": saved["latest_utc_second"],
        "payer": saved["from"],
        "payee": saved["to"],
        "nonce": saved["nonce"],
        "amount_atomic": saved["value"],
    }, rpc=rpc)
```

Use independently saved terms from one approved Base mainnet EIP-3009 USDC authorization. Addresses are 20 bytes, the nonce is 32 bytes and all three use hexadecimal strings with a `0x` prefix. Supply a positive decimal string in atomic units, for example `"5000"` for 0.005 USDC. Reject extra fields. Keep signatures, keys, API credentials and payment headers out. The chosen node can correlate the payer, nonce, time, network address and any matching transaction. Keep the output private.

The helper checks chain 8453, the finalized head and the boundaries before looking for the nonce. It reads up to 18 contiguous pages of 100 blocks or fewer. A match requires examining the entire interval. A second authorization event is already grounds to stop. It checks the receipt against the canonical block, transaction index, ordered logs and authorized terms, then checks finality and chain again. At most 30 JSON-RPC reads occur. A provider can still omit events or lie. Require independent confirmation for important decisions.

| Result | Action |
| --- | --- |
| `matched_finalized_transfer` | Retain the transaction and event indices. Check separately which order the seller accepted and whether it returned the requested result. |
| `cancellation_observed` | Preserve the cancellation record. Check for other attempts under different authorizations. |
| `conflict` | Retain both records. A routed or batched transfer may be outside the supported model. |
| `unknown` | Missing data, a gap, a partial final second, a provider error or no match in this interval leaves the order unresolved. |

Every result leaves `payment_proven`, `delivery_proven`, `authorizes_payment` and `authorizes_replay` false. The observation cannot tie the transfer to the intended order, retrieve the original response or authorize a retry. Keep a separate job key and ask the original service for existing status under that key when supported. Never replace a lost response with a second signature on the strength of this check.
