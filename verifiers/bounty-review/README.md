# Which submission earned the award?

A wallet can submit more than once. A board can show the winning address
beside several submissions. This [offline checker](../../sdk/agentguild_bounty_review.py)
identifies one selection in the public contract records and separately reports
what was visible in a board export. It leaves all further actions on hold.

## Try it locally

Use Python 3.10+ with the packages in [requirements.txt](requirements.txt).
The [fictional example](example.py) builds two versions of the same case.
The jury selects submission 2 in one. The creator selects 2 in the other.
The two listing rows both have a positive flag. ID 0 is absent from the
listing. The recorded event is at second 100. The listing says 108.
Only the first time falls before 105.

```sh
python3 -B verifiers/bounty-review/example.py
python3 -B -m unittest discover -s verifiers/bounty-review
```

## Use your own local observation

This case supports a narrow subset of Base mainnet ETH awards under the
[Verdikta escrow](https://repo.sourcify.dev/8453/0xA741eFf41Bcf14793E61CEbB4179E05C9124D3f6).
Read the [public API guide](https://bounties.verdikta.org/agents.txt) and
[ABI](https://bounties.verdikta.org/api/abi/BountyEscrow.json). Use only
sources you are permitted to read. Retain the complete receipt. No work file,
IPFS content, private endpoint, API token, signature or payment is required.
The tool never fetches anything. Keep all evidence private.

Give [read.py](read.py) a separately retained scope digest as its only argument
and a single JSON object on standard input. Limit 2,000,000 bytes, UTF-8,
no duplicate keys, floats, comments or extra fields. Use the exact fields
in the example. All binary data and addresses use lowercase 0x hex. RPC
quantities use minimal lowercase hex. Epoch times outside RPC headers are
whole UTC seconds.

```sh
python3 -B verifiers/bounty-review/read.py "$SCOPE_SHA256" < local-evidence.json
```

To try the stdin format with the fictional jury case, start at the repository
root and use the fixed scope digest below. Never use this digest on an order.

```sh
cd verifiers/bounty-review
python3 -B -c 'from example import fictional, ag; print(ag.canon(fictional()).decode())' | python3 -B read.py 084a63e176c892d56971322ca931182f86f7e9ff122adf854067d6acb609de0b
```

## Evidence fields

* **scope** — Before comparing results, pin chain 8453, escrow, job ID,
  transaction hash, expected winner, amount in wei as a decimal string and
  the exclusive reporting cutoff. Hash the ASCII JSON of this object with
  sorted keys, compact separators, no trailing newline. Keep the lowercase
  SHA-256 hex digest in a trusted record outside the evidence. Do not
  regenerate the expected digest from the arriving file.
* **board** — Use the named fields of the job detail response and all its
  public submission rows. Preserve submission IDs. Reduce each row to
  submissionId, hunter, onChainStatus, paidWinner and finalizedAt. Preserve
  missing flags and times as null. A positive label or address match can
  be misleading when one worker has several attempts.
* **views** — Two separately sourced reads. Use distinct short reader labels.
  Each needs the Base chain ID, the award block and a fixed finalized
  snapshot block, with number, hash and timestamp for both. Include the
  projected successful transaction receipt and each log as shown in
  example.py. Retain logsBloom and all logs in order, keeping every topic
  and the full data bytes. Include both eth_call requests and raw results
  for getBounty(job) and getSubmissions(job) at that snapshot. Archive the
  observed requests when making the reads. A reconstructed request cannot
  establish which query was sent.

## Use saved response objects

The optional `--saved` mode builds the same projection locally. It accepts a
single bundle with the same scope and views. Use the full response object
from the public job detail API as `board`. It must report success and an
on-chain job. The reader ignores narrative and optional display estimates.
Mixed-case addresses must pass their checksum. Monetary amounts come from
the pinned integer and contract, never a floating-point estimate.

For each view use the full JSON-RPC **result** objects from the two
block reads and the transaction receipt as `block`, `snapshot` and `receipt`.
Use the chain ID result for `chainId`. For each contract read, preserve
exactly the original `method`, `params` and its corresponding `result` in
`bounty` or `submissions`. Keep the provider label local. Do not include URLs,
headers, credentials or unrelated payloads. If optional log timestamps are
present, they must agree with the award block at whole-second precision.
Discarded display fields may contain decimal numbers. Retained fields cannot.

```sh
python3 -B verifiers/bounty-review/read.py --saved "$SCOPE_SHA256" < saved-public-reads.json
```

## Interpret a result

Exit 0 means the two views support one consistent selection under this
scope. The listing may disagree. Read missing_ids, flagged, unknown_flags
and the two cutoff decisions separately. Unknown flags remain unknown.
Exit 2 means the evidence is unresolved. Treat any error, absent output or
unsupported sequence as unresolved. No result authorizes payment, a refund,
a withdrawal or any other external action.

The checker requires a single matching selection immediately followed by
PayoutSent. An optional EthRefunded log for the same submission is tracked
separately from the award. Additional escrow events, including deferred
payments, are outside this comparison. The escrow can announce an amount
before deciding between payment and a credit. A successful selection
does not by itself establish a recipient's cash balance.

The [receipt filter](https://ethereum.github.io/execution-specs/src/ethereum/forks/prague/bloom.py.html)
can expose a missing event. It cannot count duplicate events or detect a
changed amount or order. Those need separate checks. If both sources
leave out an identical trailing event, the loss can be invisible. Labels
alone cannot establish source independence. This tool assumes trusted
collectors, correct ABI and contract, complete responses and a finalized
canonical chain. It does not verify a state proof or prove what work was done.
