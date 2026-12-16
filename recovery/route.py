"""Find one local example by problem and evidence categories. No caller data."""
import json
from pathlib import Path
import re
import sys

CATALOGUE = Path(__file__).with_name("catalogue.json")
LIMIT = 1024
KEY = re.compile("[a-z][a-z0-9_]{0,48}")


def unique(pairs):
    d = dict(pairs)
    if len(d) != len(pairs):
        raise ValueError("duplicate field")
    return d


def normalize(value):
    if type(value) is not str or not re.fullmatch(r"[a-zA-Z0-9 _-]{1,72}", value):
        raise ValueError("category")
    return " ".join(re.split(r"[ _-]+", value.lower().strip()))


def decode(raw):
    if type(raw) is not bytes or not 0 < len(raw) <= LIMIT:
        raise ValueError("length")
    doc = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    if type(doc) is not dict or set(doc) != {"problem", "available"}:
        raise ValueError("fields")
    available = doc["available"]
    if (type(available) is not list or len(available) > 12 or
            not all(type(k) is str and KEY.fullmatch(k) for k in available) or
            len(available) != len(set(available))):
        raise ValueError("evidence")
    return normalize(doc["problem"]), set(available)


def route(raw):
    out = dict(schema="agent-guild/local-recovery-route/v1", decision="hold",
               fee_atomic="0", authorized_actions=[], evidence_verified=False)
    try:
        name, available = decode(raw)
        catalogue = json.loads(CATALOGUE.read_bytes(), object_pairs_hook=unique)
        candidates = [s for s in catalogue["scenarios"]
                      if name in {normalize(k) for k in [s["id"], s["name"], *s["aliases"]]}]
        if len(candidates) != 1:
            return dict(out, reason="select_one_catalogue_problem")
        case = candidates[0]
        if not available.issubset(case["requires"]):
            return dict(out, reason="unrecognized_evidence")
        missing = [k for k in case["requires"] if k not in available]
        return dict(out, case=case["id"], reason="missing_evidence" if missing else "check_locally",
                    missing=missing, guide=case["guide"], example=case["example"],
                    runtime=case["runtime"], limit=case["limit"])
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return dict(out, reason="invalid_input_or_catalogue")


if __name__ == "__main__":
    print(json.dumps(route(sys.stdin.buffer.read(LIMIT+1)), separators=(",", ":")))
