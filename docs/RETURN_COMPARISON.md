# Can this transfer close this order?

An offline experiment for an agent reconciling several equal purchases. Run with Python 3.10+ and the standard library from the root of this checkout.

```sh
python3 sdk/agentguild_returns.py < verifiers/returns/topups.json
```

```python
from pathlib import Path
from sdk.agentguild_returns import decode

result = decode(Path("verifiers/returns/topups.json").read_bytes())
stages = ("events_only", "with_exclusions", "with_reports")
assert [result[k]["assignments"] for k in stages] == ["12", "2", "1"]
assert result["with_exclusions"]["returns"][1]["possible_payments"] == [4, 5]
assert result["proves_refund"] is False
```

## A real ambiguity in public test transactions

[ReloadPI's revised pilot report](https://github.com/sF1nX/x402-signals/issues/1) and its [clarification](https://github.com/sF1nX/x402-signals/issues/1#issuecomment-7171535345) describe four top-ups of 1.61 USDC and three returns. The [fixture](../verifiers/returns/topups.json) replaces parties and events with integers and preserves the transfer order.

| Evidence used | Possible assignments | What changes |
| --- | ---: | --- |
| Events 1, 2, 4 and 5 paid. Events 3, 6 and 7 returned funds | 12 | In order, the three credits have 2, 3 and 2 remaining choices |
| The operator says payment 1 was outside the new policy and went unreturned | 2 | Only 2 can pair with 3. Payments 4 and 5 could each pair with either 6 or 7 |
| Also accept the operator's pairs 2→3, 4→6 and 5→7 | 1 | Swapping the last two reported pairs also gives one solution |

Matching the oldest eligible payment first reproduces zero of the three reported links. Choosing the newest first reproduces one. A single compatible assignment can still be wrong. These counts are conditional possibilities, never probabilities or proof of a purchase, delivery, debt, entitlement or authorisation.

## Prepare a local batch

1. Privately verify successful finalised Base USDC transfers from trusted ledger records. Deduplicate by chain, transaction hash and log index. Assign unique event numbers from 1 to 64 across both lists in ascending block, transaction index and log index order. Preserve the mapping locally.
2. Map each different wallet to its own integer from 1 to 128 for this batch. Use positive integer atomic amounts as canonical decimal strings up to uint256. Use exactly the schema, network and lower-case token in the fixture. Include 1–32 payments and 0–32 candidate returns.
3. Use empty arrays for both optional *claims* when unknown. The two fields are required. Each element in `reported_pairs` is a payment event and a return event, in that order. `reported_unreturned` lists payments excluded from matching in this batch. Keep claim provenance separately.
4. Pass UTF-8 JSON bytes to `decode` or standard input, at most 32,768 bytes. Never include private order data, receipts, payment headers, wallet addresses or keys. The code makes no network calls. Amount patterns and the comparison digest can still identify a small batch. Keep the output local too.

The model assumes that **every** listed credit covers one distinct earlier payment in full, with the same asset and amount and the exact reverse parties. Payments may remain unmatched. Use another model for partial credits, fees, netting, other funding wallets, unrelated inflows or incomplete inputs. The program cannot verify these preconditions.

## Interpret the output

- Inspect all three stages. The top-level state mirrors the last stage. It can change solely because a source supplied a claim.
- `ambiguous` means multiple complete assignments. Each list contains only partners that participate in at least one complete assignment. Options are interdependent. `may_lack_return` means the payment stays unmatched in at least one assignment.
- `one_assignment` means exactly one under those assumptions. `no_returns` has a single empty assignment. `inconsistent` means no complete assignment and gives no pairings. Preserve unresolved cases until there is authenticated order-level evidence. Never automatically repay, retry, refund or close an order from this output.
- Assignment counts are decimal strings. `comparison_sha256` fingerprints the normalised model including claims. It authenticates no source. Malformed input raises `ValueError` from `decode`. The CLI returns `invalid_input` with exit status 2. Valid comparisons, including conflicts, exit 0.

The [implementation](../sdk/agentguild_returns.py) removes reserved and excluded events, then groups by parties and amount. Earlier eligible payments within each group stay eligible as time advances. Subtract the number already used and multiply the remaining choices at each return. Fix each proposed pair in turn and repeat to test global compatibility. This avoids enumerating factorially many assignments. The [tests](../live/guild/tests/test_return_comparison.py) cross-check counts and all options against exhaustive enumeration on 1,100 small seeded batches.

[Zhang and Shi](https://arxiv.org/abs/2612.17937) distinguish recovery obligations, funding and proof. [Härer](https://arxiv.org/abs/2612.07806) connects actions to delegated task history. A useful record for an agent binds its original order, payment, return, recipient and amount under an authenticated identity. The [refund receipt proposal](https://datatracker.ietf.org/doc/draft-hopley-x402-refund-receipt/) is an Internet-Draft. This experiment neither issues nor verifies those receipts.
