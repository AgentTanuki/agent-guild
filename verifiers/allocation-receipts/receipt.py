"""Keep one deterministic calculation record per local input. Do not act on it."""
from hashlib import sha256
import json
from pathlib import Path
import sys

root = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(root / "sdk"), str(root / "verifiers" / "threshold-queries")]
import agentguild_allocation_receipts as A
import check as inbound


def encode(result):
    return json.dumps(result, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def run(raw):
    reject = dict(version=A.VERSION, decision="hold", reason="invalid_request",
                  authorized_actions=[], source_verified=False, transfer_verified=False, bookable_units=None)
    if type(raw) is not bytes or not 0 < len(raw) <= inbound.MAX:
        return reject
    try:
        obj = json.loads(raw.decode("ascii"), object_pairs_hook=inbound.unique, parse_int=inbound.number,
                         parse_float=inbound.reject, parse_constant=inbound.reject)
        if type(obj) is not dict or obj.pop("mode", None) != "review":
            return reject
        required = inbound.BASE | inbound.REVIEW
        if (not required <= obj.keys() <= required | inbound.BOTH | inbound.ANSWER or
                any(v is None for v in obj.values())):
            return reject
        for key in ("plan", "events", "index"):
            if key in obj:
                if type(obj[key]) is not str:
                    return reject
                obj[key] = obj[key].encode("ascii")
        record = A.explain(**obj)
    except (ValueError, RecursionError):
        return reject
    if record["reason"] == "conditional_evidence":
        record["input_sha256"] = sha256(raw).hexdigest()
        record["record_sha256"] = sha256(encode(record)).hexdigest()
    return record


def same_record(raw, saved_line):
    """Byte check including one final LF. Protect the original request separately."""
    if type(saved_line) is not bytes:
        return False
    record = run(raw)
    return record["reason"] == "conditional_evidence" and encode(record) + b"\n" == saved_line


if __name__ == "__main__":
    line = sys.stdin.buffer.read(inbound.MAX + 1) if len(sys.argv) == 1 else b""
    sys.stdout.buffer.write(encode(run(line)) + b"\n")
