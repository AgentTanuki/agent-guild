"""Check an existing local copy using an independently pinned manifest digest.

Never downloads or executes listed files. Run only independently trusted code.
"""
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
HEX = re.compile("[0-9a-f]{64}")
REL = re.compile(r"(?:sdk|recovery|verifiers)/[A-Za-z0-9_./-]{1,152}")


def validate(ok):
    if not ok:
        raise ValueError("hold")


def content(root, name):
    validate(type(name) is str and REL.fullmatch(name)
             and all(p not in ("", ".", "..") for p in name.split("/")))
    p = root / name
    validate(p.resolve() == p and p.is_file() and p.stat().st_size <= 524288)
    return p.read_bytes()


def verify(root, pin):
    validate(type(pin) is str and HEX.fullmatch(pin))
    data = content(root, "recovery/files.json")
    validate(sha256(data).hexdigest() == pin)
    info = json.loads(data.decode("utf-8"))
    validate(info["schema"] == "agent-guild/recovery-files/v1")
    rows = info["files"]
    validate(type(rows) is list and 1 <= len(rows) <= 128)
    validate(all(type(item["bytes"]) is int and 0 <= item["bytes"] <= 524288 for item in rows))
    validate(sum(item["bytes"] for item in rows) <= 2 * 1024 * 1024)
    seen = set()
    for item in rows:
        name = item["path"]
        validate(name not in seen and name != "recovery/files.json")
        file = content(root, name)
        validate(len(file) == item["bytes"] and sha256(file).hexdigest() == item["sha256"])
        seen.add(name)
    validate({"recovery/catalogue.json", "recovery/route.py", "recovery/verify.py"} <= seen)
    return {"listed_bytes_match": True, "count": len(seen), "authorized_actions": []}


if __name__ == "__main__":
    try:
        validate(len(sys.argv) == 2)
        print(json.dumps(verify(ROOT, sys.argv[1])))
    except (ValueError, OSError, KeyError, TypeError, RecursionError, RuntimeError, OverflowError):
        print(json.dumps({"listed_bytes_match": False, "authorized_actions": []}))
        sys.exit(1)
