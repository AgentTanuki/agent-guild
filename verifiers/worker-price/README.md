# Check a recovery request when a different worker takes over

Start with [eight synthetic inputs and expected outputs](example.json).
The file is 10,055 bytes including its final LF. SHA-256
`0e72f3abb6e3957c62cfd39e8dcd48dddf968904ab8f156b16d1deeda1ffa601`.
You can compare two rows without running anything. No wallet or account.

The operation is a read of an existing job after a lost response. Some sellers
charge for reads. A status check that costs one worker nothing can be metered
for another. AG v1 preserves legacy guidance if a caller omits `status_fee`.
A tool that discards the field can therefore erase an explicit warning.

| Case | Before sending to AG | What the v1 decision still requires |
| --- | --- | --- |
| A field disappeared, or the deadline could have arrived | Stop locally | No request |
| Either side saw a possible charge | Preserve `may_charge` | Hold |
| Older record without a fee, or current access unknown | Use `unknown` | Hold |
| Both sides checked the same free read | Preserve `verified_free` | Recheck the read and its binding locally |
| Both checked, but a refund is pending | Preserve the refund observation | Wait for transfer evidence |

## Use the same function for both paths

The trusted coordinator prepares **redacted observations only**. It stores
the current digest, local context and exclusive deadline separately from the
forwarded packet. Every receiving worker checks the packet with that stored
record **before** processing a proposed update. A worker can tighten the
price limit without changing the original observations. To incorporate a
genuinely new fact such as delivery or changed terms, have the trusted
coordinator issue a fresh revision and retire the old one.

```python
import json
from agentguild_worker_price import Hold, prepare, resume

original = b'{"attempts":[{"purchase":1,"terms":1,"authorization":1,"settlement":"confirmed","transfer":1,"delivered":false,"job_lookup":"client_key","status_fee":"verified_free"}]}'
# Both numbers and the context below are fixed only for the example.
scope = b"synthetic/order-1/v1"
until = 1800000030
packet, pin = prepare(original, context=scope, valid_until=until)

# In a real handoff recover pin, scope and until from authenticated local state.
try:
    body = resume(packet, expected=pin, context=scope, valid_until=until,
                  now=1800000025, clock_error=1, local_fees={1: "may_charge"})
except Hold:
    body = None  # Never fall back to the unchecked packet.
if body is not None:
    assert json.loads(body)["attempts"][0]["status_fee"] == "may_charge"
```

[Python reader](../../sdk/agentguild_worker_price.py), standard library, 3.10+.
Only a successful output is suitable for the free advisory
`guild_x402_reconcile` tool or [HTTP route](../../docs/PURCHASE_RECOVERY.md).
Nothing in this reader authorizes a payment, replay, refund or external read.
Require a fresh local check before any action. Keep automatic payment and
redirects disabled. Coordinate competing workers using a [shared journal](../../docs/STATUS_JOURNAL.md).
No synthetic feedback should be sent to a live service.

## Portable comparison

* Reject duplicate keys and unrecognized fields. The allowed strings are the
  ASCII categories in the reader. References are integers 1 to 32. Preserve
  array order and distinct JSON types. At the original only, translate a missing
  or unspecified fee to `unknown`. Do this for every attempt.
* Serialize compact JSON in ascending key order at every level, with no newline.
  The digest is SHA-256 over ASCII `agent-guild/worker-price/1`, one LF, the
  32 raw SHA-256 bytes of the local context, the exclusive UTC deadline as
  eight unsigned big-endian bytes in seconds and the serialized body.
  The sample shows hex for readability. The library uses 32 bytes.
* Treat the clock error as a conservative whole-second bound, including
  rounding. Stop when `now + clock_error >= valid_until`. Check the digest
  **before** mixing in current local observations. Do not issue a new pin from
  the worker's version of the packet.
* The local map uses integer purchase numbers. Each entry covers all attempts
  of that purchase under the receiving worker's own access. When uncertain
  use `unknown`. Choose the most restrictive value across all attempts and
  that map, with `may_charge` first, then `unknown`, then `verified_free`.

The caller must protect and refresh its own checkpoint. A plain digest supplies
no identity, revocation or storage. Use a distinct private context of 16 to
4,096 bytes per revision bound locally to the real job, principal, seller and
observed terms. A different job can have identical redacted bytes. The
caller must authenticate the actual operation separately. No private context,
pin, amounts, keys, identifiers or order details belong in an AG request.
This check cannot recover an observation already lost before preparation.

The [synthetic delegation comparison](https://github.com/AgentTanuki/agent-guild/tree/1f3a79d28535dd1857a21f7c47f6469d990c3dba/verifiers/constraint-replay)
motivated this check. To compare results offline, use `python3 -I -S test_example.py`
and optionally `node verify.mjs` from this directory. The [HTTP and MCP test](../../live/guild/tests/test_worker_price.py)
also exercises both paths through the same local adapters.
