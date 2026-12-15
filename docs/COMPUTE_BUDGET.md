# Will a one-GPU job fit the budget?

This local experiment screens [Lium's public node feed](https://docs.lium.io/developers/public-nodes-feed)
for one job on one node. It takes a public file, your own policy and your UTC
clock. The [Python helper](../sdk/agentguild_compute.py) uses only the standard
library. No account, network, API key, callback, telemetry or payment.

A low per-GPU rate can require a whole node. An availability flag can coexist
with zero free devices. A cheaper spot instance can be interrupted. Keep
`authorizes_payment`, `authorizes_rental` and `authorizes_replay` false on every
path. Missing evidence calls for a hold.

## Try the synthetic example

In [the fixture](../verifiers/compute/trial.json) the agent needs one H100
for a maximum of 3,600 billed seconds. The cap is $3, including $0.20 set
aside. Identifiers and rows are fictional. All budgets use integer millionths
of a US dollar, independent of payment instrument.

| Listed rate per GPU-hour | Seller minimum | Smallest order covering this run | Result |
| --- | ---: | ---: | --- |
| $1.99 | 8 | $15.92 | Reject. Larger order required and over budget. |
| $2.00 | 1 | $2.00 | Compare only if spot is acceptable. |
| $2.80 | 1 | $2.80 | Compare. The reserve leaves zero room for a price rise. |
| $1.50 | 1 | Unavailable | Reject. No devices free even though the flag is true. |

From the checkout, with Python 3.10 or newer:

```python
import json
from pathlib import Path
from sdk.agentguild_compute import screen

example = json.loads(Path("verifiers/compute/trial.json").read_bytes())
def run(which, pin=None):
    sample = example[which]
    data = json.dumps(sample["inventory"], separators=(",", ":")).encode()
    return screen(data, policy=example["policy"], now_utc=sample["now"], pin=pin)

first = run("initial")
assert [x["compute_usd_micros"] for x in first["candidates"]] == [2000000, 2800000]
chosen = first["candidates"][0]["pin"]
second = run("later", chosen)
assert second["state"] == "hold"
assert "terms_changed" in second["blocked"][0]["reasons"]
assert not second["authorizes_rental"]
```

The later price is still below the budget. It changed, so the retained
comparison fails. A cheaper replacement node cannot inherit a prior decision.
The machine-readable fixture includes the expected observations. The
[tests](../live/guild/tests/test_compute_budget.py) exercise the code locally.

## Compare fresh listings

* Supply the exact response bytes of [the public feed](https://lium.io/api/public/v1/nodes)
  from the designated HTTPS origin. Verify provenance yourself. Input bytes
  alone cannot prove the origin. Respect the provider's one-minute cadence.
  A full response, including its generation time, is required. A search
  snippet is insufficient.
* Provide a trusted UTC observation time and a policy separate from the feed.
  Use explicit model labels and acceptable [tiers](https://docs.lium.io/pod-users/node-tiers).
  Secure, spot and flex are distinct. When the job cannot be interrupted or
  moved, exclude both spot and flex. Do not match substrings or infer GPU
  memory and connectivity from a short model name.
* Set the maximum **billed** time, including any chargeable setup and shutdown
  delay. The estimate is the stated hourly price times the larger of the
  requested and minimum counts, times seconds divided by 3,600, rounded **up**
  once to a whole millionth. An order that would require extra GPUs is
  rejected even when the cap would cover it. No automatic quantity changes.
  `reserved_usd_micros` is a subtraction from the cap. No funds are reserved.
* Check both clocks. `feed_ttl_seconds` limits inventory age.
  `verification_ttl_seconds` limits the age of the node's last validator check,
  a different event. The experiment's two-minute and thirty-minute choices
  are examples. A stale or future inventory blocks all candidates. A node
  with unknown stock or validation time cannot pass.
* The list of candidates is ordered by computed cost, with node ID breaking
  ties. It is a comparison, with no permission to act. On a subsequent
  read, supply a locally retained candidate's complete `pin` to restrict
  the result to that node, an unchanged policy and a newer snapshot.
  Never retry a failed comparison without its pin to make the check pass.
  For automated consumers, check `state`, `blockers` and `candidates`. An
  individual blocked row may have no issues if its entire feed expired.
* The pin covers source, model, installed count, tier, country code, GPU
  memory, interconnect, seller minimum, listed rate and the policy. Current
  availability and both timestamps are checked afresh. Store the pin with the
  operation key in your own trusted journal. A digest cannot authenticate a
  seller or survive replacement of the journal by an adversary.

The CLI form is `python3 sdk/agentguild_compute.py POLICY_JSON [PIN_JSON]`.
Pipe the public bytes to stdin. The CLI uses the system UTC clock. Do not
supply keys, private workload data, credentials, scripts or rental links.
Output is one JSON document. Exit 2 means invalid input. A valid hold can
exit 0. The library raises `ValueError` for an invalid envelope. Hold if
parsing or the invocation fails.

Maximum input is 4 MiB and 4,096 nodes. The policy accepts 1–64 exact models,
one or more known tiers, 1–1,024 GPUs, up to 365 days of billed time, an
inventory age up to one day and verification age up to a year. A duplicate
node ID or JSON member invalidates the snapshot. An incomplete individual
listing is excluded. Rates must be positive JSON numbers exactly
representable in millionths of USD. No binary floating-point arithmetic
is used in the comparison.

## Before any commitment

The calculation uses reported prices for the selected duration. It cannot
enforce a time limit, reserve a machine, verify a funded account or establish
the final bill. Check the [provider's billing rules](https://docs.lium.io/pod-users/billing),
applicable price, image, storage, backups, fees, location, driver, required
capacity and an enforceable stop condition independently. Do not rent if the
worst-case obligation is unknown or outside authority. A rechecked listing
says nothing about whether a prior job started. After a timeout use the
original provider's authenticated read path, preserving the same operation
key. See [recovery boundaries](PURCHASE_RECOVERY.md).
