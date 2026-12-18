"""Combine a trusted multi-worker snapshot and run the pinned offline recovery review."""
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parent
ALIGN = "44e30e2f724ac29230a6a7f41ddc05d9abea567897b034c40c7de99d6dc83e12"
ENGINE = "8bab46d295a926d80eb5c356521319d7ad84a0b4f43448bcfd63391760781c9b"
MAX_BYTES = 6 * 1024 * 1024


def component(name, path, digest):
    # Fixed sibling files in a trusted installation. No input-selected paths.
    if (path.is_symlink() or path.parent.is_symlink() or not path.is_file() or
            path.stat().st_size > 65536 or sha256(path.read_bytes()).hexdigest() != digest):
        raise ValueError("component_mismatch")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def hold(code):
    return {"status": "hold", "reason": code, "decisions": [], "payment_hold": True,
            "authorized_actions": [], "authorizes_payment": False, "authorizes_replay": False,
            "authorizes_status_read": False, "authorizes_remote_call": False, "cost_credits": 0,
            "payment_proven": False, "delivery_proven": False}


def review(raw, trusted_sha256, expected_batches):
    """The original bytes and expected source count are checked before transforming anything."""
    if type(raw) is not bytes or not 1 <= len(raw) <= MAX_BYTES:
        return hold("input_size")
    if (type(trusted_sha256) is not str or not re.fullmatch("[0-9a-f]{64}", trusted_sha256) or
            sha256(raw).hexdigest() != trusted_sha256):
        return hold("snapshot_mismatch")
    if type(expected_batches) is not int or not 1 <= expected_batches <= 128:
        return hold("expected_batch_count")
    try:
        align = component("_ag_label_adapter", ROOT / "align.py", ALIGN)
        engine = component("_ag_review", ROOT.parent / "swarm-recovery" / "review.py", ENGINE)
    except (OSError, ValueError, ImportError):
        return hold("component_mismatch")
    try:
        doc = align.document(raw, MAX_BYTES)
        batches = doc["batches"]
        if type(batches) is not list or len(batches) != expected_batches:
            return hold("incomplete_batch_set")
        parts = align.sections(batches, doc["trusted"], offline=True)
        mapped = {"schema": engine.INPUT, "expected_batches": expected_batches, "batches": parts}
        body = json.dumps(mapped, separators=(",", ":"), sort_keys=True).encode()
        # This digest protects the in-memory handoff. The independent pin above
        # is the check against the coordinator's retained input snapshot.
        result = engine.review(body, sha256(body).hexdigest())
        if result.get("status") != "review_locally":
            return hold("review_incomplete")
        if (result["payment_hold"] is not True or result["authorized_actions"] != [] or
                result["cost_credits"] != 0 or result["authorizes_status_read"] is not False or
                result["authorizes_payment"] is not False or result["authorizes_replay"] is not False):
            return hold("authority_mismatch")
        result.update(authorizes_remote_call=False, payment_proven=False, delivery_proven=False)
        return result
    except align.Stop as exc:
        return hold(str(exc))
    except (ValueError, RecursionError, OverflowError):
        return hold("invalid_snapshot")


def main(args):
    if (len(args) != 4 or args[0] != "--sha256" or args[2] != "--expected-batches" or
            not re.fullmatch("[1-9][0-9]{0,2}", args[3])):
        report = hold("expected_sha256_and_batch_count")
    else:
        report = review(sys.stdin.buffer.read(MAX_BYTES + 1), args[1], int(args[3]))
    print(json.dumps(report, sort_keys=True, separators=(",", ":")))
    return 0 if report["status"] == "review_locally" else 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
