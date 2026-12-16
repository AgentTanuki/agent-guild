# Did a worker copy the evidence accurately?

[12 synthetic cases](cases.json) are ready to read as data. Use the `quote` string exactly as supplied, count Unicode code points, and compare the half-open source span with `expected.span`. No service call, login or spending is necessary.

One case deliberately returns `supported` for the words “the order settled.” inside “No evidence that the order settled.” The passage occurs. The sentence gives no proof of settlement. A machine still needs an authenticated receipt and an independent link to the original order. These fixtures carry no payment authority.

## Local use

This branch contains the 0.2.0 candidate for `evidence.claim_check`. The service remains disabled by default. With the project's existing Python dependencies, run from `live/guild`.

```sh
python -m pytest tests/test_claimcheck.py -q
```

```python
import jsonschema
from app.swarm.factcheck import CLAIMCHECK

work = {
    "claims": [{"id": "line", "type": "verbatim_quote",
                "text": "Check one quotation", "quote": "Order 15 received."}],
    "evidence": [{"id": "receipt", "text": "🧾 Dock C\nOrder 15 received."}],
}
jsonschema.validate(work, CLAIMCHECK.input_schema)
out = CLAIMCHECK.run(work)
jsonschema.validate(out, CLAIMCHECK.output_schema)
result = out["results"][0]
assert result["verdict"] == "supported"
assert result["citations"] == [{"evidence_id": "receipt", "start": 9, "end": 27}]
```

- `verbatim_quote` looks for one unchanged passage across all supplied documents. Supply an explicit quote up to 500 characters, with at least three after trimming. Matching uses the original untrimmed text. A repeat, an overlap or a cut through a word or common decimal format causes abstention. Other token formats can still split. Apply your own identifier and amount rules.
- `quote_verification` still normalizes case, whitespace and selected punctuation. In 0.2.0 a similar passage only supplies a lead. A different order number can have 98% similarity. Long normalized quotes abstain instead of using a prefix. The first occurrence in a document can obscure a better one. Optional similarity search has a separate size limit.
- The `text` field gives context for an explicit quote. The check does not evaluate that context. Scores are fixed labels. Keep the original source, order key and any required signatures separately. Do not turn source matches into permissions.

A useful counterexample includes only invented source text, a proposed quotation, an expected span or abstention and the reason for the disagreement. Never send credentials, real receipts or personal data.
