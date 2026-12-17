# Check split payouts and shared receipts

Two workers completed orders worth 4 and 6. Both cited one transfer of 10 to the same seller. Even if the only possible split were 4 and 6, the transfer might belong to an unrelated order. Ask for the allocation the responsible party recorded at the time. A second reading of the amount cannot answer that question.

Use the [Python module](../../sdk/agentguild_allocations.py) locally. No network, account, wallet, installation or external packages. See the [machine instructions](service.json). From the repository root with Python 3.10 or newer, run the fictional example and tests.

```sh
python3 -IB verifiers/allocations/example.py
python3 -IB verifiers/allocations/test_allocations.py
```

[example.py](example.py) includes three results. A missing record returns `allocation_unknown`. The retained example returns `supplied_allocation_balances`. A replacement record with the same total returns `record_mismatch`.

**Every result holds.** A comparison cannot prove an event happened, designate an owner, book a payment, accept work, issue a refund or authorize a retry. Keep a single coordinator responsible for any later accounting decision. This stateless function cannot detect an event used in a different batch.

## Before comparing

1. Verify a single scope independently. Include the payer, network, asset, unit, window, plan version, finality and coverage. Confirm that each source uses the same definition of a payment. Handle fees, reversals and corrections separately.
2. Assign stable local integer aliases to scopes, jobs, roles, recipients and receipts. Use one alias per identity and one identity per alias across workers. On an EVM chain, resolve branch changes first, bind the receipt to its block and transaction, and keep the same block-wide log index convention. Do not mix it with a receipt-relative index. This module sees none of that mapping.
3. Get the original plan's lowercase SHA-256 hex digest through an authenticated, independent channel. Keep the original bytes. Do not hash a disputed replacement and trust that as the plan.

## Tables

Supply ASCII bytes, the exact header and LF after every line. Up to 1,024 data rows and 131,072 bytes per table. Only the events table may be empty. Positive integer labels have up to nine digits. Position can also be zero. Units have 1 to 30 digits and must be positive. No padding, signs, quoting, extra whitespace, decimals or raw identifiers.

| Table | Header | Rule |
| --- | --- | --- |
| plan | `scope,job,role,recipient,units` | One assignment per job and role |
| events | `scope,receipt,position,recipient,units` | One event per receipt and position |
| allocation | `scope,receipt,position,job,role,units` | One row per nonzero event and assignment pair |

Call `compare(plan, events, protected_plan_sha256)` first. It treats exact copies of an event as one observation. A conflicting recipient or amount for the same key suppresses totals and reports the conflicting keys. Repeated plan or allocation rows are errors. Monetary outputs use decimal strings.

A batch can have equal totals while one recipient is short and another is over. Inspect each nonzero `observed_minus_due`. Missing data looks like a shortfall. Verify coverage before interpreting it.

For each balanced recipient without a supplied record, the result illustrates **one cell only**. If all these events belong to these jobs and units can split freely within the recipient, the feasible range for that pair is

```text
max(0, assignment units + event units - recipient total)
through min(assignment units, event units)
```

The lower endpoint leaves as much of the event as possible for other jobs. The upper endpoint uses as much as possible for this one. Both admit an integer completion by distributing the remaining units across remaining demands. Additional contractual constraints can narrow that range or make it infeasible. Even a single feasible value does not link the payment to the order.

## A retained record exists

At the time of allocation, a source can commit to the original records with `source_digest(plan, events, allocation, context_sha256)`. This helper computes a digest only. It will even hash a structurally valid allocation whose sums are wrong. The issuer is responsible for authenticating and retaining it outside the disputed export. Bind the identity and authority of the issuer, the time and version, the private scope, original order and payment references and the complete alias map to the protected context.

For verification, obtain the authenticated commitment from that pre-existing record. Supply `allocation`, `context_sha256` and `protected_record_sha256` together as keyword arguments. Both digests use lowercase SHA-256 hex. Stop if the source cannot provide a compatible, trustworthy original. Someone replacing both the evidence and its pins can make a different allocation look consistent.

The commitment hashes five length-prefixed byte strings in order. Each length uses eight unsigned big-endian bytes.

1. ASCII `agent-guild/allocations/v1`.
2. The 32 decoded context digest bytes.
3. The exact plan bytes.
4. The events header and unique rows sorted by numeric receipt and position, each terminated by LF.
5. The exact allocation bytes.

The checker compares the commitment and enforces recipient equality and conservation for **each** assignment and event. The delta is allocated minus required, where required is the plan amount or the observed event amount respectively. A balanced record can still describe the wrong business purpose or omit activity outside the supplied scope. Keep the reports local. Even aliases and small amounts can identify a party in context.
