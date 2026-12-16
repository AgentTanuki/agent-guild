"""Two locally fabricated terminal jobs. No API key, payment or network."""
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
from agentguild_inference import Capture, File, Sent, review, seal  # noqa: E402

SCOPE = sha256(b"fictional order only").digest()
ENDPOINT = "/v1/responses"


def encode(item):
    return json.dumps(item, separators=(",", ":")).encode()


def rows(items):
    return b"".join(encode(item) + b"\n" for item in items)


def fixture(label, outcomes):
    """Construct one tiny fictional job. Reorder results relative to inputs."""
    inputs, outputs, errors = [], [], []
    for key, state in outcomes.items():
        inputs.append(dict(custom_id=key, method="POST", url=ENDPOINT,
                           body=dict(model="fictional", input="Task " + key)))
        result = dict(custom_id=key, id="req-" + label + key, error=None, response=None)
        if state == "missing":
            continue
        if state == "expired":
            result["error"] = dict(code="batch_expired")
            errors.append(result)
        elif state == "failed":
            result["response"] = dict(status_code=503, body={"error": "unavailable"})
            errors.append(result)
        elif state == "result":
            result["response"] = dict(status_code=200, body={"output": "example"})
            outputs.append(result)
        else:
            raise ValueError("unknown example")
    raw = rows(inputs)
    # Some retries reuse exactly the same uploaded input.
    sent = Sent("batch_" + label, "in-" + sha256(raw).hexdigest()[:12], sha256(raw).hexdigest())
    out = File("out-" + label, rows(reversed(outputs))) if outputs else None
    err = File("err-" + label, rows(reversed(errors))) if errors else None
    status = "expired" if "expired" in outcomes.values() else "completed"
    batch = dict(id=sent.batch_id, object="batch", status=status, endpoint=ENDPOINT,
                 input_file_id=sent.input_file_id, output_file_id=out and out.file_id,
                 error_file_id=err and err.file_id,
                 request_counts=dict(total=len(inputs), completed=len(outputs), failed=len(errors)))
    return sent, Capture(encode(batch), File(sent.input_file_id, raw), out, err)


def example():
    first = fixture("one", {"A": "result", "B": "expired"})
    second = fixture("two", {"A": "expired", "B": "result"})
    sent, snapshots = zip(first, second)
    pinned = seal(SCOPE, sent, snapshots)  # In use, do this during trusted capture.
    separate = []
    for entry, files in (first, second):
        args = SCOPE, (entry,), (files,)
        findings = review(*args, pinned=seal(*args))
        separate.append([f.custom_id for f in findings if f.state == "review_expiry"])
    together = review(SCOPE, sent, snapshots[::-1], pinned=pinned)
    return {"synthetic": True, "separate_review_candidates": separate,
            "combined": [asdict(row) for row in together],
            "combined_review_candidates": [f.custom_id for f in together if f.state == "review_expiry"],
            "authorizes_payment": any(row.authorizes_payment for row in together)}


if __name__ == "__main__":
    print(json.dumps(example(), indent=2))
