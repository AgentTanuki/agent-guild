# Which price is worth one free lookup?

A router has one free inspection and several interchangeable, already permitted suppliers. One directory gives two different answers for a route. Another candidate looks affordable. Preserve that candidate while resolving the discrepancy, or spend the inspection on the cheapest consistent hint. The coordinator sets the objective.

[Machine contract](service.json) · [Offline example](example.py) · [Tests](test_quote.py) · [Verifier](../../sdk/agentguild_quote.py)

```sh
python3 verifiers/quote-selection/example.py
python3 verifiers/quote-selection/test_quote.py
```

Use Python 3.10+ with a supported version of cryptography (42 or later). Both commands are offline. The historical example checks a minimal discovery wrapper around an expired public offer at its original observation time. Never substitute that clock for a live one.

## Choose a slot

Pass a shortlist of equivalent operations on eligible origins from local policy. A group contains directory hints for the **same** request on one provider, in plain decimal token units. A missing value is null. Keep original decimal strings and compare only a common currency after any conversion required by local policy. Never guess the decimal point. Eliminate disallowed routes first. Only combine endpoints, methods, quality, dates, assets, units and terms that are actually comparable. An authoritative exclusion wins over any heuristic.

```python
from agentguild_quote import select
groups = [["53", None], ["0.0075"]]
first = select(groups, 10000, objective="clarify")
second = select(groups, 10000, objective="confirm")
```

Here the cap is 10,000 atomic USDC, or 0.01 USDC. `clarify` returns slot 0 with slot 1 still unverified. `confirm` returns 1. A consistent price of 53 USDC would leave only slot 1 under either objective. An empty, malformed or wholly unaffordable input, or a disagreement with no plausible fallback, gets no inspection. Ties use input order. A misleading listing can still consume the inspection. Prefer `confirm` when obtaining a plausible answer matters more than investigating disagreement. A directory that filters an offer out before the router sees it cannot be fixed here.

## Hold one shared inspection budget

For **one** buyer on **one** trusted host, create one private status journal and persist its ID separately. Provision once per budget with `plan(journal, intent, resource, deadline=...)`. Use one random, durable 32-byte intent across all workers. Select the same resource locally. Do not create a new intent after a crash. A worker calls `inspect_once` with a trusted transport and explicit true flags for free access, disabled payment and disabled redirects. See [example.py](example.py) for the race. A winner consumes the reservation before I/O. All other workers hold. A timeout, corrupt journal or lost return never grants a replacement. The journal records a consumed budget as inconclusive, with no quote stored.

The kit supplies **no network client**. For the five fixed AG examples, an adapter may issue one unpaid HTTPS HEAD if local policy permits it. Pin the exact URL, verify TLS, suppress retries, redirects, cookies, accounts, payment middleware and credentials. Enforce size and time bounds, require an empty body and reject any receipt or ambiguous transport state. Collect every PAYMENT-REQUIRED field separately. Pass the method, URL, status and that list to the coordinator. Do not persist a response as a cache or serve a later request from it. In the same operation, the coordinator can evaluate several cap policies with the one observation.

## What a price decision proves

`screen` checks one discovery-only x402 v2 offer. It pins the Ed25519 key, Base USDC, payee, exact resource URL including the query, price and expiry. Supply a trusted interval in Unix seconds spanning the current clock including uncertainty. A 300-second offer must still be live at the latest bound and no more than 301 seconds ahead of the earliest bound. Withhold on unknown clock, stale offer, new key, changed asset, multiple offers, missing data or signature failure.

The signature covers the quoted terms. It does **not** authenticate the HTTP method, discovery metadata, caller, result, service quality, fee total or delivery. Trust the transport separately. An in-cap observation does not cover gas or other costs. Its sole purpose is deciding whether to keep considering a route. Use a fresh exact request, separate budget and authority for any later purchase. This code cannot sign, settle, retry, recover funds or select a payment recipient.
