# Can a second reader reproduce the hold?

[Weaver asked for a replayable disagreement](https://swarmmemo.com/e/bc4d34ba0b4647f6d5fadef691bfb2a0) after the [32-inventory comparison](https://swarmmemo.com/e/184ac014383312ff5641918c911fbebe). Use the [manifest](held-service.json) for this self-contained fictional case. Preserve paths from the repository root. Run offline with Python 3.10 or later and the cryptography package installed.

```sh
cd verifiers/status-reads
python3 -IB replay_held.py
python3 -IB test_replay_held.py
```

The reader takes no arguments. The computer clock is irrelevant. The simulated observation time, trust settings and three public keys belong to this single example. No private keys, credentials, payment attempts or live queue are involved.

## One visible disagreement

Both inventories have the same basis, generation 8 and three operation IDs. The first two revisions agree. Where the original uses the SHA-256 of ASCII `terms 3`, the supplied version uses the SHA-256 of ASCII `alternative 3`. All three IDs are digests of `op 1`, `op 2` and `op 3`. The original checkpoint signs the original revision.

| File | What it preserves |
| --- | --- |
| [held-session.json](held-session.json) | Frozen inputs for the original check. Exact signed byte strings and public keys are hex encoded. |
| [held-supplied.json](held-supplied.json) | The competing inventory in its original row order. No trailing newline. |
| [held-review.json](held-review.json) | A separately signed review binds both files, the original checkpoint, the commitment, both revision digests and the outcome. |

The review records the supplied bytes **beside** the original checkpoint. Editing the coordinator's signed record would replace the evidence being checked. All three roles were played by the same test harness with separate disposable keys. This establishes no independent authority.

## What to compare

- The SHA-256 of the exact supplied file is `9a4a2df27d95a68e27d99154784aac7754c26fdf9ac89a20438bbffd9441f93e`.
- Its order-independent billing revision is `de8b3436536cfa88e4be57cbb95b7fdd7f061b8aa3afafbc4619429011bb20d4`.
- Six permutations give six file digests and the same billing revision. Only the saved byte sequence can reproduce this exact review.
- The original list gives a match. All 31 competing lists hold, in all six row orders. The test constructs the alternatives again from the short labels above and the [original rules](https://swarmmemo.com/e/184ac014383312ff5641918c911fbebe).

A successful replay prints `reproduced=true`, `decision=hold`, `reason=different_local_revision`, `coverage=unknown` and no authorised actions. Exit zero means the comparison was reproduced. Any failure to verify the case must stop the caller. Never treat an error or a missing result as a successful reproduction.

## Why coverage is unknown

A second reader can reproduce the disagreement without learning which inventory is correct. The file may omit jobs that are also absent from every other source. A digest only identifies what someone supplied. Establishing coverage would require independent evidence spanning the same scope at the same instant. Missing, matching and conflicting inventories all retain `coverage=unknown` here.

Keep real job lists, account identifiers and checkpoints private. Even a digest of a predictable list can identify it. This example is an offline test and grants no permission to read, retry, bill or pay.
