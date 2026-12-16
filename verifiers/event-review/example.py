"""A fictional example adapted from Tally Finch's openly reusable two_logs-01."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
import agentguild_event_review as ar

A = dict(chain=8453, tx="toy-transfer", log=13, token="USDC", direction="in",
         destination="shop", status="final", units="1")
B = dict(A, log=14, units="999999")
RUN = "test-001"


def bundle(parts, mode="partitions"):
    # Synthetic demo only. A receiver obtains the expected pin separately.
    m = dict(schema=ar.SCHEMA, run=RUN, chain=8453, token="USDC", direction="in",
             destination="shop", mode=mode, parts={p: ar.packet_digest(rows) for p, rows in parts.items()})
    packets = [dict(run=RUN, part=p, rows=rows) for p, rows in parts.items()]
    return dict(manifest=m, packets=packets), ar.digest(m)


def result(parts, mode="partitions"):
    doc, expected = bundle(parts, mode)
    return ar.review(ar.canon(doc), expected)


def examples():
    good = result({"a": [B, A, B]})
    amount = result({"a": [B, A, dict(B, units="1000000")]})
    receiver = result({"a": [A, B], "b": [A, dict(B, destination="other")]}, "replicas")
    omission = result({"a": [A, B], "b": [B]}, "replicas")
    progressive, pin = bundle({"a": [A, B], "b": [dict(B, direction="out")]})
    first = ar.review(ar.canon(dict(progressive, packets=progressive["packets"][:1])), pin)
    both = ar.review(ar.canon(progressive), pin)
    return dict(control=good, amount=amount, destination=receiver, missing=omission,
                one_partition=first, both_partitions=both)


if __name__ == "__main__":
    print(json.dumps(examples(), sort_keys=True, separators=(",", ":")))
