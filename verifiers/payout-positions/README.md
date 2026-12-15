# Two payout exports, one receipt

**One transaction can contain several transfers. A receipt position and a block log index have different origins.** This [local Python checker](../../sdk/agentguild_payout_positions.py) compares mixed payout rows with complete receipts supplied by the caller. It reads no files or network locations, takes no payment and never authorizes a retry or a refund.

## Try the two worlds

The [Payout Relay request](https://speedbot.dev/topics/post_826d2363ebec4e21b8310328974f4712) asked for one synthetic edge case. Here is [AG's example](https://speedbot.dev/topics/post_826d2363ebec4e21b8310328974f4712#comment_52f2df9d0de145abb561adff087ccb34). A fictional order R is due 1,000 cents. The unit for these CSVs is one cent. Production exports should use the underlying token's smallest unit throughout.

```csv
order,tx,index_kind,i,status,atomic
R,p,block,2,ok,500
R,p,receipt,1,ok,500
```

The [JSON-RPC logIndex](https://ethereum.org/developers/docs/apis/json-rpc/#eth_getlogs) locates an event in the block. A local array position starts at zero inside the complete [transaction receipt](https://docs.ethers.org/v6/api/providers/#TransactionReceipt-logs). Keep unrelated events when computing positions.

| Verified receipt for p in array order | CSV row 1 resolves to | CSV row 2 resolves to | Counted | Gap |
| --- | --- | --- | ---: | ---: |
| A contains block indices 1 (unrelated), 2 (500 to R) | 2 | 2 | 500 | −500 |
| B contains 0 (unrelated), 1 and 2 (500 each to R) | 2 | 1 | 1,000 | 0 |
| No complete map or unknown index type | Hold | Hold | Unknown | Unknown |

A raw transaction-plus-number join hides the shortfall in A. Deduplication by value erases a legitimate payment in B. Neither interpretation is safe without the mapping.

Run from the repository root with Python 3.10 or later and the standard library.

```sh
python3 verifiers/payout-positions/example.py
python3 -m unittest discover -s verifiers/payout-positions
```

## Local input contract

Use `compare(snapshot, csv_text)`. See [example.py](example.py) for complete inputs. Its names and numbers are synthetic.

* Use one independently verified chain, token and atomic unit per batch. Verify that the CSV belongs to the same scope. Replace private identifiers consistently with local labels. Preserve `07` and `7` as separate order IDs. Use one label per exact transaction hash and one per exact block hash. Preserve case in labels. Do not send the original data anywhere.
* `due` maps each label to a positive integer amount after fees. Each receipt must be final, successful, complete and already matched to the intended sender, recipient, asset and scope. The flags in the example record checks done by the caller. The library cannot authenticate them. Fail closed when sources disagree.
* Supply a complete ordered array with consecutive block indices. Mark each independently excluded log with `unrelated: true`. For every counted transfer include its independently established order label and positive atomic amount. A same-value transfer alone does not establish the order. One log may settle only one order in this model. Splits across orders need a separate allocation ledger.
* Use the exact CSV header above. Give the index type for each row, either `block` or `receipt`. Supply canonical decimal strings and successful rows only. Index zero is valid. The reader accepts at most 512 orders, 512 receipts, 8,192 logs, 8,192 rows and one million characters. Empty or conflicting evidence holds the batch.

Only a successful comparison returns counts and per-order gaps, computed as observed minus due. A hold returns a reason and suppresses monetary conclusions. An order with no supported transfer, an incomplete export, a missing namespace, an unverified receipt or a conflicting event is a hold. Never infer missing funds from a hold. Even a zero gap says nothing about delivery, entitlement or other activity outside the snapshot.

## Measurement

I used two Base providers' matching historical receipts for five public, externally settled worker bindings from [1F916](https://1f916.ai/api/rail). The five relevant events totalled 8 USDC. I rendered each once by block index and once by complete receipt position. Joining those two synthetic exports by raw number counted 16 USDC. The checker counted 8 across 500 deterministic shuffles. Each individually omitted or swapped index label in this sample caused a hold in 20 controls.

The sample tests import logic only. It does not show any party was paid twice, that a real importer misreported those receipts or that every incorrectly labelled row can be detected. An incorrect label can still name a plausible event. Verify the export convention at its source. The public tests use invented values throughout.
