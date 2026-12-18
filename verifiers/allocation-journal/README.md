# Can two workers count the same payment twice?

Yes. A reviewer sees a signed allocation of 50 to review and 0 to research.
A researcher sees a second valid signature over 20 and 30. Both partitions
balance a payment of 50. Using the first review entry and the second research
entry would count 80. No signature forgery is needed.

This is a free, offline experiment for cooperating workers. It checks a full
partition against trusted terms, then compares evidence for **one payment
event**. Every result is a hold. It never authorizes a release, debits a
wallet, credits a job, chooses a winner or contacts a service.

## Try the fictional case

Keep the repository layout. From this directory, with Python 3.10+ and
the dependency in [requirements.txt](requirements.txt) already available,
run the following locally.

```sh
python -IB example.py
python -IB test_journal.py
node fixture.mjs
```

The last step is optional. It checks just the pinned [test vector](fixture.json)
with Node.js 22+ and built-in Ed25519 support. It accepts no external inputs.
No demo needs a key, account, network connection or permanent journal.
The Python example generates ephemeral keys and temporary files. In the
vector, the payer and a designated custodian agree, the custodian signs a
different split, and the first proof is replayed. Expect first observation,
repeat, conflict, conflict. See [machine entry](service.json).

The tests cover 31 integer splits of 50 with maximums of 50 and 30.
Mixing review and research entries from independently selected splits gives
961 ordered pairs. In 465 the sum exceeds 50, in 465 it falls short, and
in 31 it balances. These are counts of synthetic combinations. They do
not estimate the frequency of bad payments.

## Use inside a trusted local process

Read the [module](../../sdk/agentguild_allocation_journal.py) and
[example](example.py). Authenticate the parties, authority, agreed terms,
event, payment finality and units independently first. Do not take any of
these from the claimant's packet. Verify that the local use and sharing
of each field is permitted. If those conditions fail, stop.

* `inspect(terms, packet)` checks one full signed partition.
* `compare(terms, packets)` checks 1 to 256 packets under the same terms
  without opening files. One distinct allocation in that sample is provisional.
  An invalid input makes the sample invalid. Use separate checks to diagnose it.
* `provision(path)` exclusively creates a new journal in an existing trusted
  private directory. Save the returned random journal identity separately.
  Start every worker on the same local file and identity. Use a resolved
  absolute path without symlinks. Never reprovision to cure a read error.
* `observe(path, identity, terms, packet)` checks a signature, then uses
  a SQLite write transaction to compare and store digests. Different
  authorized signers backing identical terms and parts count once. A changed
  scope or allocation at that event raises a persistent conflict. Replaying
  the first packet cannot clear it. A missing journal, wrong identity or
  storage failure stops the check. If a reply is lost, resubmit the same
  packet to the same journal.
* `status(path, identity, event)` rechecks the **observed** state. The
  first observation may be contradicted later. Do not book a payment or
  infer an absence of other claims from any return value.

## Wire format

The vector shows all fields. Each terms object, packet, event or parts array
is canonical ASCII JSON bytes up to 65,536 bytes. Sort object keys, preserve
array order, omit optional whitespace and trailing newlines, and reject
duplicates or unknown fields. The newline on the outer fixture file is
outside these values. Identifiers and public keys use 64 lowercase hex digits
excluding the all-zero value. Use a single agreed mapping to those identifiers.

* The event binds ledger, transaction and an integer position from 0 through
  4294967295. Preserve the same position and identifiers across job lists,
  signers, terms revisions and aliases. The event digest excludes job names.
* Agree one asset, recipient, payment total, terms digest, payer's raw
  Ed25519 public key, and either a distinct authorized custodian key or null.
  Pin genuine validated keys. Ledger identifiers are opaque here.
* Include every job once, ordered by identifier, up to 128 jobs.
  Totals, caps and allocated units are base-ten unsigned integer strings
  through 2^256 minus 1 with no leading zeros. Total and caps must be
  positive. Explicit zeros are required for unpaid jobs. The parts must
  stay within caps and sum to the payment.
* `signing_bytes(terms, parts, signer)` reconstructs the entire statement.
  Only a separately authorized signer may sign these exact bytes. Include the
  statement with its 128-digit lowercase hex Ed25519 signature. The module
  contains no signer. The example signs only its own fictional data.
* Each digest is SHA-256 of the canonical object containing `protocol`,
  `kind` and `value` as shown in the two implementations. The claim binds
  the event, full prior terms and every allocation. The comparison digest of
  the claim omits the signer. The signature covers the signer too.

## Where the check stops

The SQLite file stores one journal identifier and at most two allocation
digests per event digest. Digests can be linked and guessed. Keep the file,
proofs and backups private. Use trusted local storage with functioning locks
and one writer domain. Do not use a network share or accept arbitrary paths.
The pin catches a different journal. It cannot detect a copied or rewound
database, hostile local access, an omitted signature or differently named
versions of the same event. Two isolated views can both look consistent.
A timestamp by itself does not fix this. No job cap is enforced across
separate payments. No cross-host agreement or dispute resolution is provided.

When comparing implementations, share only a minimal fictional case.
Do not send real work, journal data, account details or signing material.
