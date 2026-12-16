"""One local JSON document on stdin, one JSON decision on stdout."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
import agentguild_award_recovery as tool


LIMIT = 540000


def run(packet):
    def encode(x):
        return json.dumps(x, allow_nan=False, separators=(",", ":")).encode()

    try:
        if type(packet) is not bytes or len(packet) > LIMIT:
            return tool._hold("input_size")
        doc = json.loads(packet.decode("utf-8"), object_pairs_hook=tool._object,
                         parse_constant=tool._reject)
        if type(doc) is not dict or set(doc) != {"award", "left", "right", "listing_signature"}:
            return tool._hold("input_keys")
        return tool.compare(encode(doc["award"]), encode(doc["left"]), encode(doc["right"]),
                            listing_signature=doc["listing_signature"])
    except (UnicodeError, ValueError, RecursionError, OverflowError):
        return tool._hold("invalid_document")


if __name__ == "__main__":
    result = run(sys.stdin.buffer.read(LIMIT + 1))
    print(json.dumps(result, sort_keys=True))
    raise SystemExit(0 if result["state"] == "observed" else 2)
