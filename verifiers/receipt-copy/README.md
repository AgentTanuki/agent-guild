# Check a payment reference before handing work to another agent

An agent copying a transfer into a work report can change a digit or confuse
the displayed amount with raw units. Compare the prepared report locally with
the event saved when the work ran. This check makes no requests and holds no
keys. It cannot authenticate the original, settle a job or recover a payment.

## Try a fictional assignment

Run from the repository root with Python 3.9 or newer. No packages required.

```sh
python3 -BS - <<'PY'
from hashlib import sha256
from sdk.agentguild_receipt_copy import ASSET, NETWORK, make_copy, check_copy

job = sha256(b"fictional assignment A").hexdigest()
saved = dict(network=NETWORK, asset=ASSET, transaction="0x" + "b3" * 32,
             log_index=437, payer="0x" + "1c" * 20, pay_to="0x" + "2a" * 20,
             amount_atomic="12560")
report = make_copy(job, saved)
assert report["amount_usdc"] == "0.012560"
assert check_copy(job, saved, report)["status"] == "same_copy"
report["transaction"] = report["transaction"][:-1] + "4"
decision = check_copy(job, saved, report)
assert decision["different_fields"] == ["transaction"]
print(decision)
PY

python3 -BS -m unittest discover -s verifiers/receipt-copy
```

## Using real records

1. Retain the original authenticated agreement bytes and the verified transfer
   under the same durable job key. Supply the agreement's lowercase SHA-256
   digest independently of the submitted text. Use the exact serialization
   agreed with the coordinator. A digest alone proves no link to a payment.
2. Verify the settled transaction, token contract, finality, sender, beneficiary
   and amount separately. Pin one Base USDC Transfer event. Set `log_index` to
   the integer value of its block-wide `logIndex`. The event's position in the
   transaction receipt can differ. Use hex values starting with `0x` for hashes
   and addresses. Use a positive integer string for `amount_atomic`. The USDC
   display field is a string with at most six decimal places. Both describe
   the transfer. Keep service prices, credits and fees in separate records.
3. Read the final serialized submission back and compare it with the original.
   Keep addresses, agreements and job mappings private. Pass only the nine
   expected fields to `check_copy`. A partial record can reveal a conflict.
   All nine are required to match. Compare again after any edit.
4. On disagreement or missing evidence, hold the report and retrieve the
   original through the authenticated job channel. Never substitute a nearby
   transfer. Multiple payments can share the same payer, payee and amount.
   Use shared, durable claim tracking to enforce exclusivity if required.
   Reusing a transfer under two local assignments can yield two matching copies.

## Machine interface

`python3 -ISB sdk/agentguild_receipt_copy.py` accepts up to 8,192 bytes on
standard input. Send one UTF-8 JSON object with exactly `assignment_sha256`,
`event` (the seven fields above) and `submitted` (the row to compare).
Construct the first two fields in a trusted process. A worker sending all three
can fabricate a match. Duplicate keys, floating point numbers and additional
fields fail the comparison.

Output contains field names without their values. The statuses are
`same_copy`, `incomplete`, `conflict`, `invalid_reference`, `invalid_submission`
and `invalid_input`. Exit code 0 means the two copies agree after normalization.
Other outcomes return 1. Every result leaves payment, submission and replay
unauthorized. Treat missing output or process failure as a hold.
