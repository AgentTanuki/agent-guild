"""List or check one worker's files. No network, writes, imports of kit modules or execution.

Run only an independently trusted copy. The pin must come from a trusted
source. Code on disk cannot vouch for itself or the caller's environment.
"""
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
INDEX = "recovery/workers.json"
SELF = "recovery/verify_worker.py"
HEX = re.compile("[a-f0-9]{64}")
KEY = re.compile("[a-z][a-z0-9_]{0,31}")
PATH = re.compile(r"(?:sdk|recovery|verifiers)/[A-Za-z0-9_./-]{1,152}")
CAP = 524288
HOLD = dict(decision="hold", authorized_actions=[], fee_atomic="0", requests_sent=0)


def need(b):
    if not b:
        raise ValueError("unverified")


def safe(name):
    need(type(name) is str and (name in ("LICENSE", "NOTICE") or
         (PATH.fullmatch(name) and not any(t in ("", ".", "..") for t in name.split("/")))))
    return name


def load(root, name, pin, n=None):
    need(root.is_absolute() and type(pin) is str and HEX.fullmatch(pin))
    f = root / safe(name)
    need(f.resolve() == f and f.is_file())
    with f.open("rb") as s:
        raw = s.read(CAP+1)
    need(0 < len(raw) <= CAP and (n is None or n == len(raw)))
    need(hashlib.sha256(raw).hexdigest() == pin)
    return raw


def distinct(pairs):
    obj = dict(pairs)
    need(len(pairs) == len(obj))
    return obj


def check(root, pin, case, mode="plan"):
    try:
        need(mode in ("plan", "check") and type(case) is str and KEY.fullmatch(case))
        first = load(root, INDEX, pin)
        index = json.loads(first, object_pairs_hook=distinct)
        need(index["schema"] == "agent-guild/worker-checks/v1" and
             index["decision"] == "hold" and index["authorized_actions"] == [] and
             index["fee_atomic"] == "0" and index["network"] is False)
        need(index["verifier"] == SELF)
        verifier = load(root, SELF, index["verifier_sha256"])
        task, = [item for item in index["checks"] if item["case"] == case]
        path = "recovery/workers/" + case + ".json"
        need(task["file"] == path)
        raw = load(root, path, task["sha256"])
        doc = json.loads(raw, object_pairs_hook=distinct)
        need(doc["schema"] == "agent-guild/worker-files/v1" and doc["case"] == case and
             doc["network_required"] is False and doc["fee_atomic"] == "0" and
             doc["decision"] == "hold" and doc["authorized_actions"] == [])
        files = doc["files"]
        need(type(files) is list and 1 <= len(files) <= 40)
        wanted = {"LICENSE", "NOTICE"}
        for k in ("entry", "guide", "example", "service"):
            wanted.add(safe(doc[k]))
        seen, total = set(), 0
        for row in files:
            need(type(row) is dict and set(row) == {"path", "bytes", "sha256"})
            f, n, sha = safe(row["path"]), row["bytes"], row["sha256"]
            need(f not in seen and not f.startswith("recovery/"))
            need(type(n) is int and 0 < n <= CAP and type(sha) is str and HEX.fullmatch(sha))
            seen.add(f)
            total += n
            need(total <= 2*1024*1024)
        need(wanted <= seen and type(task["bytes"]) is int and total == task["bytes"])
        if mode == "check":
            for item in files:
                load(root, item["path"], item["sha256"], item["bytes"])
        return dict(HOLD, case=case, mode=mode, files=files, guide=doc["guide"],
                    payload_bytes=total, index_bytes=len(first)+len(raw)+len(verifier),
                    listed_bytes_match=True if mode == "check" else None)
    except (OSError, ValueError, KeyError, IndexError, TypeError, RuntimeError, OverflowError):
        return dict(HOLD, reason="unverified", listed_bytes_match=False)


if __name__ == "__main__":
    args = sys.argv[1:]
    result = (check(ROOT, *args) if len(args) in (2, 3) else
              dict(HOLD, reason="arguments", listed_bytes_match=False))
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    raise SystemExit(0 if "files" in result else 2)
