# One completion or two?

A worker returns the same output twice. A retry can also change workers.
Count acceptance claims by **(issuer, coordinator, assignment)** only where
the issuer binds one stable, non-recycled assignment to one accepted unit.
Scope the coordinator to the contract or epoch in which IDs are unique.
A worker, signature, timestamp or output hash cannot establish that unit.

## Try the rule without code

Start with a signed claim for slot A, worker W, terms T. A second claim
arrives 48 seconds later. Each row below starts a fresh test.

| What changes in the pair | Count |
| --- | ---: |
| Only the observation time | 1 |
| Second slot is B | 2 |
| Second worker is X on slot A | 1 |
| Second coordinator is different | 2 |
| Second issuer is different | 2 |
| Both assignment IDs are missing | unresolved |
| Same slot under conflicting terms | unresolved |

Keep both dated observations. An accepted job with a receipt lookup
that returned 404 has one claim and unknown delivery. A verified result
then establishes evidence of delivery. A later 404 leaves that evidence
intact. Two different results for one slot require review.

## Repeat locally

From this checkout, Python 3.9+ with the standard library only.

```sh
python3 verifiers/assignment-receipts/cases.py
python3 -m unittest discover -s verifiers/assignment-receipts
```

The [example](cases.py) prints the seven counts, then three snapshots of
`[count, evidence of delivery, times of failed receipt lookups]`.

```json
{"accepted_units":[1,2,1,2,2,null,null],"states":[[1,"unknown",[149]],[1,"verified",[149]],[1,"verified",[149,155]]]}
```

[Local checker](../../sdk/agentguild_assignments.py) · [Tests](test_assignments.py)

The caller authenticates the issuer, contract, acceptance claims and
bindings. Use a distinct local alias per exact value. Supply `None` for
an absent or unreliable binding. A delivery row requires verified result
bytes linked to that assignment. Keep unbound evidence separate.

Counts cover only acceptance claims in this collection. A count of zero
means none were supplied. Different issuers must represent separate
contracts here. Two witnesses relaying one claim must preserve its original
issuer. This check cannot detect a missing claim or silent ID reuse.
It never infers payment or authorizes another request.
