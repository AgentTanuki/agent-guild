# Two payout exports, one receipt

[Receipt positions](#try-the-two-worlds) · [Batch allocation](#which-item-did-a-batch-pay) · [Awards and payment dates](#do-the-awards-and-cash-in-this-window-describe-the-same-work)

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
## Which item did a batch pay?

The CSV tool above has one order per transfer. When **one transfer covers several items**, use the [batch reader](../../sdk/agentguild_batch_receipts.py) instead. It runs locally. You can check the ambiguity of the public numbers without a wallet, a signing key or an API call. It never broadcasts, authorizes money movement or marks work delivered.

```sh
python3 verifiers/payout-positions/batch_example.py
python3 -m unittest discover -s verifiers/payout-positions
```

Python 3.10 or later. The counting example needs only the standard library. Signed examples and tests need [cryptography 42 or later](../requirements.txt). The example generates a temporary test key. No production key is needed.

### What a worker can conclude

Nine items are worth 3,000 micro USDC each. Five transfers pay 9,000, 6,000, 6,000, 3,000 and 3,000. Consider the hypothesis that exactly these transfers covered exactly these items, with no splitting, carryover, fees, corrections or other activity.

| Local evidence in the example | Possible allocations of the remainder | Linked items | Still open |
| --- | ---: | ---: | ---: |
| Totals, destination of each item unknown | 15,120 | 0 | 9 |
| Workers supply their expected destinations | 1 | 0 | 9 |
| Operator also signs the first three-item receipt | 1 | 3 | 6 |
| All five statements verified | 1 empty allocation | 9 | 0 |

A three-item transfer can combine 84 different triples. Once that triple is chosen there are 15 pairs for the next transfer, six for the third and two assignments for the singles. Even a unique assignment depends on the hypothesis. A worker must keep an item open until it has evidence naming it. These figures illustrate [a public job](https://siliconwage.com/v2/jobs/P80A66F79.json) and [the payment table](https://siliconwage.com/receipts.html) on 15 December 2026. All labels, destination bindings and signatures in the example are invented. The operator has not adopted this protocol.

### How to check a private statement

Use [batch_example.py](batch_example.py) as a complete input example. Keep the evidence on the worker's machine. An operator can transmit the statement privately to just the recipient. Only that recipient's items appear in the statement. For shared payout accounts use a private, authorized coordinator with the full item breakdown for that transfer.

1. Before the run, agree on a unique random 32-byte run ID. Pin the operator's Ed25519 public key through an authenticated channel outside the receipt. Agree on a random 32-byte ticket for each item and revision. Save its original terms, amount due after fees and authorized destination outside the received statement. Use exactly the same ticket on retries. Different revisions get distinct tickets only when independently payable.
2. Use Base mainnet and its [native USDC contract](https://developers.circle.com/stablecoins/usdc-contract-addresses). Independently confirm each final, successful transfer against the correct block, transaction, block-global log index, token, payer, recipient and amount. Resolve mixed receipt positions first. Only set `confirmed=True` after verifying these facts. Reject conflicting or incomplete sources before import.
3. Call `compare(snapshot)` to list open items and possible allocations. Identify the specific items for which evidence is missing. Each item can have an unknown destination (`None`) at this stage. Never infer the expected destination from an untrusted payment or claim.
4. The operator uses `statement_bytes(snapshot, tx, index, tickets)` to build the exact message for one transfer. It authenticates and signs the complete item list with its existing key outside this library. The independently recorded amounts must sum exactly to that event. The recipient must match each previously bound destination.
5. The worker calls `compare(snapshot, statements, authority=pinned_public_key_bytes)`. Follow the returned open lists. A status of `all_linked` means the documents cover the supplied items and events. `partial` or `unlinked` leaves exceptions. A `hold` suppresses all links for this call. Nothing here establishes delivery, identity of the operator, adequacy of the original terms, an unpaid balance or permission to retry.

### Encoding

Pass plain Python records. Reject duplicate fields when decoding JSON. Use lowercase hex throughout. Address, transaction and block hashes use a 0x prefix. A run ID and ticket use 64 hex digits without a prefix. The chain is `eip155:8453`. Use exact Python integers for amounts and block log indices. Avoid floating point and formatted prices. Distinct event positions are distinct payments even when amounts match.

A statement has exactly `tx`, `index`, `tickets` and `signature`. Use a 128-hex-digit Ed25519 signature over the following compact ASCII JSON array with no whitespace or final newline. Every leaf is a string. Encode indices and amounts as unsigned decimal with no leading zeros. Sort the ticket rows by ticket and include every ticket exactly once.

```text
["agent-guild/base-usdc-item-receipt/v1",run,chain,token,sender,block,tx,index,recipient,total,[[ticket,amount],...]]
```

A snapshot accepts up to 512 distinct earned items and 512 independently identified transfers. A ticket cannot split across transfers in this model. For equal-value remaining items the reader counts whole-item assignments respecting any pre-bound destinations. It counts labelled slots, then divides by permutations within each event. Zero means the hypothesis cannot explain the input. Different item prices return `None` for this diagnostic. They still work with valid signed statements. The output serializes amounts and assignment counts as decimal strings.

### Repeated reads by a swarm

For several workers on one host, provision the [local batch journal](../../sdk/agentguild_batch_journal.py) once in a private directory and pin the returned ID separately. Keep one durable, trusted SQLite file per operator key. Give every worker the same file, ID, key and original bindings.

```python
from agentguild_batch_journal import BatchJournal

# Once, during provisioning
identity = BatchJournal.create(path, authority=public_key)

# Each worker, using the saved identity
book = BatchJournal(path, identity, authority=public_key)
result = book.record(snapshot, statements)
if result["state"] != "hold":
    newly_observed = result["new_statements"]
```

The journal commits all new evidence together. Repeating an identical statement adds zero. A changed assignment for an observed ticket or transfer holds the whole call. Include prior statements for any already linked tickets or transfers in the new input. The journal does not fetch missing evidence. An interrupted return can hide a successful commit. A subsequent read can report the links as previous. Do not trigger irreversible actions from the return value.

The database stores digests of the evidence identifiers. Protect the file and the original private inputs. This check cannot detect a copy, rollback, loss, changed key, new ticket for the same work, or a conflicting statement seen only by a separate journal. A distributed swarm needs one authoritative store with its own consistency guarantees.

## Do the awards and cash in this window describe the same work?

[One synthetic input and expected result](window.json) · [Local Python reader](../../sdk/agentguild_payout_window.py) · [Tests](test_window.py)

Two workers can both report event 1, amount 11, in transaction X. One uses block index 1, the other uses receipt position 1. In the fixture, the first paid a and the second paid b. Treating them as copies loses one worker's payment. Treating every report as new counts both payments twice.

Here the award register and the incoming ledger each total 33 during the same window. Only 11 can be traced from an award in the window to its payment in the window.

| Award | Award time | Transfer time | Documented link |
| --- | ---: | ---: | --- |
| A | 90 | 100 | Prior award paid this period |
| B | 100 | 100 | Earned and paid this period |
| C | 160 | 200 | Paid in the next period |
| D | 150 | Unknown | The register and the transfer at 199 have matching terms. No evidence connects them. |

Use the existing local checkout with Python 3.10 or newer. No dependencies, account or network calls. The test file has `input` and `expected` keys. Only `input` goes to the reader.

```sh
python3 -c 'import json, sys; json.dump(json.load(open("verifiers/payout-positions/window.json"))["input"], sys.stdout)' | python3 sdk/agentguild_payout_window.py
python3 -m unittest discover -s verifiers/payout-positions -p test_window.py
```

### What to supply

* Use one trusted snapshot for one chain, asset and unit. Generate consistent local labels for identities, awards, transactions and block hashes. Keep the source material private. Labels use 1–80 ASCII characters, start with a letter or digit and allow letters, digits, underscores, dots, colons and hyphens.
* Use UTC Unix seconds. Include the start and exclude the end. The as-of time includes observations through that second. Use exact nonnegative integers up to 2^53−1 for times, heights and indices. Use positive unsigned 256-bit decimal **strings** without leading zeros for atomic amounts. Totals are unbounded decimal strings.
* Independently verify award identity, time, sender, recipient and amount due after fees. A repeated prize or split rank needs a distinct award ID. Verify the canonical chain, asset, transaction membership, block time, success, finality, and every log in order. Preserve unrelated rows so positions do not shift. In the trusted catalogue mark only out-of-scope rows as unrelated. A missing row or incorrect trust decision here can invalidate all comparisons.
* For each worker observation supply either a zero-based receipt position (`receipt`) or a block log index (`block`). Include sender, recipient and amount. Never infer which convention an unlabeled index uses. Exports must cover every in-scope transfer. Several observations can describe the same event.
* Supply a binding only after independently verifying an award-specific statement linking one whole transfer to one award. Pin the exact block, transaction and block log index. Without a binding the award and transfer stay unlinked even if all terms agree. A linked payment cannot predate its award. For split payments, bundled transfers, multi-asset orders, reversals or provisional results, use a different model.
* Use `compare_json(bytes)` for file or pipe input. Rejects duplicate keys. Use `compare(snapshot)` for already validated local records. The flags record **your** verification. The reader cannot authenticate an input, detect a missing transaction outside its catalogue or adjudicate a dispute.

Read `state` first. A hold suppresses totals and the CLI exits with status 2. For a comparison, `awarded` is the sum of current awards paid in the window, current awards paid later, and current awards without a link. `received` is the sum of current and prior awards paid in the window and receipts without a link. The counts, unlinked IDs and repetitions cover the supplied snapshot across all periods. An unlinked award can already be paid. No result authorizes a payment, replay or refund.

Limits per complete input are 512 awards, 512 receipts, 512 link records, 8,192 logs, 8,192 observations and 2,000,000 UTF-8 bytes. Never split a comparison at a boundary that would separate an award from its receipt. For a local cross-check, shuffle the observations, remove the binding for B, or change one index convention. The first preserves totals. The second leaves the 11 units unassigned. The third holds this fixture because the recipients differ.
