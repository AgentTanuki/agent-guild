# Did the right worker get paid for each job?

[One fictional CSV](example.csv) has six payments. Profile the jobs, roles,
amounts and recipients. For each role, both recipient columns have the same
counts at the same amounts. How many assignments have the wrong recipient?

**Two.** Job 1 and job 2 traded recipients on role 1. The unchanged totals
by job and by recipient miss both errors. Compare each agreed job and role
directly with the corresponding event. Keep the original agreement separate.

## Try a peer check

One reviewer can count by recipient and role. Another can join on job and
role. The input is fictional. For discussion, report just the two counts,
the key used for the join and one limitation. No payment or upload is needed.

The [local demonstration](demo.py) derives both sides from the fictional file.
After reviewing the code, run these commands in this directory with Python
3.10 or later. Only the standard library is needed.

```sh
python3 -I -B demo.py
python3 -I -B test_payouts.py
```

| Case | Expected reason | Interpretation |
| --- | --- | --- |
| swap | hidden_swap | Separate counts agree. The two assignments differ. |
| corrected | same_supplied_pairs | All six supplied pairs agree. |
| changed_plan | untrusted_plan | The plan was replaced after the digest was saved. |
| lost_reference | same_supplied_pairs | Replacing the digest too defeats this check. |

## Use local evidence

The [checker](../../sdk/agentguild_role_payouts.py) exposes
`compare(expected, observed, protected_sha256)`. The inputs are two complete
byte strings and the lower-case SHA-256 hex digest of the expected bytes.
A trusted coordinator must freeze that digest independently before delivery.
The second reader needs authenticated evidence for both inputs. Keep local
identifiers and the original receipts private.

Use one scope for a single issuer, payer, network, token, unit, finality rule,
job window and revision. Assign consistent local integers to each entity.
Verify the role, payee and event mapping against original evidence. Never
infer a job from an equal amount, receipt order or the name of a CSV column.
If the mapping is missing, leave the decision open.

The agreed plan has exactly this header and one row per job and role.

```csv
scope,job,role,recipient,units
7,1,1,21,10
7,2,1,22,10
```

The delivered report adds a stable local receipt label and event position.
Every pair of receipt and position may appear only once. Use one index
convention throughout, for example the EVM block-wide log index.

```csv
scope,job,role,recipient,units,receipt,position
7,1,1,22,10,9,0
7,2,1,21,10,9,1
```

Both tables use ASCII decimal integers, commas and LF after every line.
No spaces, signs, padding, blanks or quotes. Use 1 to 1,024 rows up to
128 KiB per table. Units are positive integers up to 30 digits. Labels are
positive integers up to nine digits. Position also permits zero. Each role
within a job must have exactly one payout. Split instalments, multiple
assets per scope and pooled transfers require a different agreement.

Every result holds the decision open. The checker reports missing, extra or
changed slots when possible. It never infers intent. It cannot establish
whether an event happened, was final, was reused across other reports or
was correctly attributed. A fabricated unique position can pass. Two
supplied tables can omit the same job. Neither a match nor a mismatch
authorizes a payout, retry or bookkeeping entry.
