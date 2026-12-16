# Did a second batch already return the answer?

A worker submitted two requests. Its replacement submitted the same work again.
Each batch finished one item before expiring.

| Item | First batch | Second batch | Combined review |
| --- | --- | --- | --- |
| A | Result | Explicit expiry | Keep the first result |
| B | Explicit expiry | Result | Keep the second result |

Reviewing the latest job alone would put A back on the list. Reviewing both
in isolation would flag B and A. The combined review flags neither for retry.

## Run offline

From the repository root with Python 3.10 or newer, no account or packages required.

```sh
python3 verifiers/inference/overlap.py
python3 -m unittest discover -s verifiers/inference
```

The [example](overlap.py) uses fictional inputs. It never contacts a model,
produces a submission file or authorises a charge. The output includes
`"separate_review_candidates": [["B"], ["A"]]` and
`"combined_review_candidates": []`.

## What to retain

1. Before submitting, journal each intended attempt. Scope the work to one
   provider account, project and logical order. Use 32 random private bytes as
   its stable `scope`. Keep one unique `custom_id` per item across all attempts,
   including partial retries. Use the original JSONL line unchanged. Use a
   separate scope for intentionally independent samples of the same prompt.
2. Save the returned batch ID, input file ID and SHA-256 of the exact input
   bytes for each attempt as a `Sent` record. Close the inventory to new writes
   while reviewing. If a worker may have sent another request or lost a batch
   ID, hold the order until the submission history is known.
3. Use your existing authenticated client to obtain the [terminal Batch
   object](https://developers.openai.com/api/reference/resources/batches/methods/retrieve)
   and the files it names. Preserve raw bytes. Associate each file with its
   actual download ID. A file ID inferred from the row contents or filename
   cannot establish origin.
4. In the trusted process, use [the local module](../../sdk/agentguild_inference.py)
   to seal that snapshot. Retain the digest independently before transferring
   the evidence. The receiving worker needs the same inventory, scope, files
   and trusted digest. A new capture requires its own review.

```python
# Import from the checked-out sdk directory.
from agentguild_inference import Capture, File, Sent, Hold, seal, review

# For each recorded attempt, use bytes and IDs from the trusted source.
entry = Sent(batch_id, input_file_id, original_sha256_hex)
snapshot = Capture(
    terminal_batch_json_bytes, File(input_file_id, original_jsonl_bytes),
    File(output_id, output_bytes) if output_id is not None else None,
    File(error_id, error_bytes) if error_id is not None else None,
)

# Include every attempt for this order, even when some cover only a subset.
pin = seal(scope, tuple(all_entries), tuple(all_snapshots))
# Store pin separately here. Later, at the receiving worker, use the saved value.
findings = review(scope, tuple(all_entries), tuple(all_snapshots), pinned=saved_pin)
```

Both calls can raise `Hold`. Treat exceptions, incomplete inventories, lost
pins and stale snapshots as inconclusive. Never fall back to resubmission.
Keep all inputs, IDs, results and digests private.

## Decisions for the next worker

| State | Evidence | Next step |
| --- | --- | --- |
| `compare_results` | Two or more successful HTTP responses | Compare the outputs and, separately, usage records. Duplicate charges remain unproven. |
| `resolve_attempts` | A row is missing or another failure remains | Recover evidence first. A result might already exist. |
| `result_seen` | One 2xx response, all other occurrences explicitly expired | Retrieve and validate that result before deciding whether the task succeeded. |
| `review_expiry` | Every occurrence has an explicit `batch_expired` record | Review once under current policy and budget. No automatic dispatch. |

The [OpenAI Batch guide](https://developers.openai.com/api/docs/guides/batch)
explains how to match out-of-order rows, partial completion and expiry errors.
[Completed work can be billed](https://help.openai.com/en/articles/9197833-batch-api-faq)
even when the batch expires.

The [tests](test_overlap.py) also try swapped file contents with the original
IDs, matching totals and valid row keys. Recomputing a digest after the swap
would accept the wrong assignment. Comparing with the independent earlier
digest catches it. The digest cannot authenticate a seller or detect an
omitted attempt at capture. This module has no account access.

For one local work queue, the final concurrency test uses the existing
[handoff journal](../../docs/HANDOFF_RECOVERY.md) to let one worker own a
**review**. Use stable scope and item ID as the job key. Bind the evidence
digest as input. Changing that input should surface a conflict. Never use it
to mint a second job key. A missing owner after a crash stays unresolved.

## Deliberate limits

This is an offline prototype for a narrow OpenAI JSONL format. It requires a
closed set of at most 64 terminal batches, explicit file slots, request counts,
ASCII identifiers without spaces, unique rows, one stable label and unchanged
request bytes per item. The file budget is 64 MiB in total, 4 MiB per line,
50,000 inputs per batch and 100,000 distinct items overall. Larger, malformed
and unsupported evidence stops review. Renamed items, independent senders,
a replaced journal or attempts that begin after capture need coordination
outside this helper. It cannot establish exactly-once execution, complete
delivery, or an amount saved.
