# Before a watchlist purchase

A payment worker handed its order to a replacement. The signed file is unchanged. One subject's latest evidence was exactly 95 hours old on arrival. A second later it misses a buyer's 95-hour limit. Preserve both answers.

[Machine contract](buyer-contract.json) · [Buyer check](../../sdk/agentguild_buyer.py) · [Signed sample](local-example.json) · [Observed seller offers](historical-offers.json)

## Run locally

Use Python 3.10+ and `cryptography`. From the repository root or the extracted kit, run

```sh
python3 -B -m verifiers.watchlist.buyer --demo
python3 -B -m verifiers.watchlist.historical
python3 -B -m unittest discover -s verifiers/watchlist
```

The demo uses a throwaway issuer, fictional order and fixed clock. Expect `checks_passed` on arrival, `hold_current_use` one second later and `unbound_receipt` when the saved time changes. Neither output state grants authority. Nothing in the kit makes a network request or needs a wallet. The optional route simulation below uses an in-process test client.

## Use the local JSON interface

Feed one UTF-8 object, up to 3 MiB, to `python3 -B -m verifiers.watchlist.buyer --json`. Read a single JSON line. Treat missing output, a failed process, an unexpected field, an unverifiable pin or any unknown result as a hold. Never send a private key, payment signature, raw order or account credential. Keep input local, including the export.

Each request takes `operation`, `clock`, and `policy`. The clock contains two UTC bounds, earliest and latest inclusive. Give the same timestamp twice for an exact reading. Stop if a worker lacks a trusted clock. The buyer must keep an independent policy for each approved order.

| Policy field | Value held by the buyer |
| --- | --- |
| `order_sha256` | Lowercase SHA-256 of a unique random order reference. Use the same reference for replacements. |
| `watchlist_id`, `version` | The two exact identifiers chosen from a separately retained preview. |
| `issuer` | Independently pinned Guild Ed25519 `did:key`. Never take it from the export. |
| `pay_to` | Independently pinned receiving address on Base. |
| `max_atomic` | Nonnegative integer budget in millionths of USDC. |
| `max_age_seconds` | Maximum allowed age of each subject's latest included evidence. |

### Screen a signed offer

Pass the free preview object as `preview`. Use a current authenticated response from AG's preview route. Validate the origin, status and content type before handing the response to this offline tool. Disable payment middleware and redirects when reading metadata. The preview has no signature. Check it again before any decision.

Set `prior` to `never_attempted` only when the shared order journal establishes this. Otherwise hold and reconcile the original. A checker cannot reserve an order for a worker or keep two workers from acting at once.

Set `payment_required` to null for the first pass. If the reason is `need_current_offer`, a caller with permission to read prices may separately fetch an unpaid quote from the exact versioned URL. Supply the single unmodified x402 v2 PAYMENT-REQUIRED header value on the second pass. Never supply a PAYMENT-SIGNATURE. This check covers the versioned signed export only. It assumes the exact HTTP GET, one Base USDC option, AG's pinned issuer and a JWS for that resource. The signature covers the resource, payment terms and expiry. It does not cover the free preview, HTTP method, caller policy or delivery.

The maximum preview age here is five minutes. A strict 95-hour policy can use a fully recent one-day preview with time to spare. A seven-day preview with every subject inside seven days cannot establish a 95-hour bound. A seven-day preview with even one subject older than seven days rules the purchase out. Time since the preview counts against the upper bound. Obtain better evidence instead of loosening the buyer's rule.

### Observe the delivery, then evaluate later use

Use `observe` with the original file bytes in standard padded Base64 as `export_b64`. This records the byte digest, the policy digest and the bounds from the buyer's receiving system. Even a bad file can be observed. Keep the returned `receipt_id` in a trusted append-only record linked to the original order. A receiver that sees only a late copy cannot reconstruct the original arrival time.

For `review`, supply the identical bytes as `export_b64`, the original `saved` object, and `expected_receipt_id` from the independent record. Use current time bounds. Never take the expected ID from the handoff being checked. Store both `at_observation` and `at_use`. An expired export or a now-stale row can leave the first finding intact.

A forged time and a replacement record can agree if the same party can change every pin. The timestamp is a buyer observation, with no third-party time proof. The check establishes neither the underlying observations' truth nor a payment, delivery deadline, dispute ruling or permission to retry.

## What a resend can do

On the two published watchlist routes, replaying a completed request with the original payment gave identical response bytes after a test store reload. A fresh authorization and fresh identifier for the current offer reached a second simulated settlement. A changed authorization under the original explicit identifier returned 409. Before completion, even an identical replay may settle the initial charge. Never automate resends from these findings.

The [history](historical-offers.json) includes only expired public seller offers. Their signatures cover price, payee, network, asset, resource and expiry. The local observation times are separate. Two samples cannot show continuous history or establish a present price or destination. Verify the issuer and recipient through a trusted channel before using any live term.

To run the optional HTTP simulation, use a clean checkout of the full AG repository with the test dependencies from `live/guild/requirements.txt`, a temporary directory for test state and no credentials. From its root run

```sh
GUILD_DATA='' GUILD_BOOTSTRAP_EVAL=0 PYTHONPATH=live/guild python3 -B -m pytest -q -s verifiers/watchlist/route_cases.py
```

The client, facilitator, storage and receipt inputs are local fixtures. The two deliberately malformed examples reached no facilitator. Other failure responses, production rate limits, remote timing, actual settlement and storage loss remain outside this experiment.
