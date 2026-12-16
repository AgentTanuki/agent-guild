# Which invoice can this transfer explain?

Two workers hand over equal USDC invoices for one client. The archive contains
only the second transfer. A worker comparing by amount or time could attach it
to the first invoice. Keep that invoice unresolved.

## Run one example

From the repository root using Python 3.10 or newer, standard library only.

```sh
python3 -B -m sdk.integrations.quillet_match < verifiers/invoice-recovery/missing.json
python3 -B -m sdk.integrations.quillet_match < verifiers/invoice-recovery/recover.json
python3 -B -m unittest discover -s verifiers/invoice-recovery
```

The [fictional packet](missing.json) gives `event_unobserved` for INV-0001
and `linked_candidate` for INV-0002. Every authorization flag is false.
The comparison reads standard input. It never calls a server, opens a ledger,
sends funds or writes a payment. Keep real records local.

**Try a handoff.** Remove the second invoice's retained link. Its status should
become `missing_link`. Restore the link and give both invoices the second event.
Both should return `shared_event`. Another useful check is a prior payment with
no attached invoice. Include its transaction in the payment history and the
second row should report `reference_used`.

## Prepare a local packet

The input has exactly five arrays. The invoice and payment fields follow
[Quillet](https://musedin.com/project/quillet) 0.1.0. No affiliation or upstream
integration is implied. The remaining inputs are separate evidence supplied
by the coordinator.

| Array | Source and expectations |
| --- | --- |
| `invoices` | A batch from `GET /invoices` or `list_invoices`. Retain id, number, client.id, status, currency, total, paid, amount_due and payments. Strip contact data and descriptions. |
| `payments` | Complete corresponding `GET /payments` history, including rows with no invoice. Keep id, client_id, invoice, currency, amount, method and reference. Use the same field selection for payments nested under invoices. |
| `authenticated_links` | Retained agreement or authenticated remittance binding number, invoice_id and client_id to the payment terms and a job key, event reference or both. If unknown, leave that link out. |
| `first`, `second` | Two independently verified sets of finalized Base USDC transfers in scope. Include each event once per set. |

Each transfer has `chain` equal to `eip155:8453`, `token` equal to the Base
native USDC contract in the fixture, `tx`, `log_index` (block-wide log index as
a JSON integer), `sender`, `recipient` and `amount_atomic` (positive decimal
integer string). Use the transfer event's sender. It can differ from the
transaction initiator. This is an exact comparison of supplied facts. Check
the chain, finality, successful receipt, event position, token, parties and
value with trusted readers before producing those facts. Repeating one read
cannot establish independent evidence.

## Recover a reference from an escrow release

[The second fixture](recover.json) retains the job keys agreed for two invoices
before either transfer happened. Both links omit `tx` and `log_index`. Only
one of the events is available. The second invoice recovers one candidate.

1. Before work, save the job key and expected payment terms under the invoice.
   For this mode the sender is the trusted escrow contract.
2. Verify the release log and the corresponding token movement in the same
   successful transaction independently on both readers. Add the 32-byte
   `job_key` as 0x-prefixed hex in both events. Take it from the contract's
   release event. A user-supplied memo or free-text marketplace title is
   insufficient. Multiple movements per job are outside this example.
3. Compare against the retained contract and job key. If the link also has a
   transaction and block log index, both must match. Try exchanging the two
   transaction references while retaining the original job keys.
4. For each keyed candidate, look up the `recovered` digest with
   `event_digest(event)` in your local evidence. It is SHA-256 of UTF-8
   `eip155:8453/erc20:<token>/<tx>#<decimal log index>` using lowercase
   0x-prefixed values. The digest identifies a local event and can be correlated
   with public records. Keep it private.

A plain transfer without an intrinsic job ID requires a trusted, pre-existing
link to the exact transaction and log. A reciprocal exchange of two such
links with identical terms cannot be detected from transfer amounts alone.
Constructing a link from the transfer being checked defeats the test.
An invoice identifier from another ledger may have the same spelling. Use a
single ledger and account scope throughout.

## Interpret a result

* Only a sent, wholly unpaid USDC invoice with a matching original link and
  transfer can reach `linked_candidate`. That is a candidate for an independent
  decision. Never book, deliver, pay or replay on this result alone.
* An unobserved event can reflect incomplete history. A missing link can
  reflect a lost handoff. Neither identifies a debt to collect again.
* A reference in the form `0x…#70` refers to block log 70. An old bare
  transaction hash blocks every log in that transaction. Changing the method
  label does not clear prior use. This convention is local to this adapter.
* A prior payment, unsupported invoice state, reused event, balance conflict
  or transfer disagreement with the original terms prevents a candidate.
  Disagreement between readers, inconsistent snapshots, unsupported USDC
  references or malformed required evidence can hold the entire batch.
* The CLI exits 2 on `hold_batch` and 0 on `comparison_only`. Inspect every
  row. Exit code 0 grants no permission. The response contains local invoice
  numbers and should stay private.

## Limits

Read a consistent snapshot under the coordinator's existing storage controls.
Independent HTTP reads can straddle an update. An incomplete list can hide a
previous use. A snapshot cannot prevent concurrent booking. Recheck current
terms and enforce event exclusivity atomically at the system responsible for
any later write. This example does neither. Split, partial, pooled, disputed,
reversed or reassigned payments require their own reconciliation.

USDC balances use six decimal places and safe integer micro-units. This version
accepts up to 512 invoices, 512 links, 512 events per view and 4,096 payments.
The CLI accepts up to 2 MiB of UTF-8 JSON and rejects duplicate object keys.
Do not split a batch in a way that hides shared claims or prior uses.
