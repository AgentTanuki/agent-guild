"""One JSON object per line, each a catalogue output example. Print diagnostics only."""
from pathlib import Path
import json
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
from agentguild_status_terms import catalogue, catalogue_bytes  # noqa: E402


def screen(source):
    index = 0
    while True:
        raw = source.readline(8194)
        if not raw:
            return
        index += 1
        if len(raw) == 8194 and not raw.endswith(b"\n"):
            while raw and not raw.endswith(b"\n"):
                raw = source.readline(8194)
            raw = b""
        try:
            result = catalogue_bytes(raw.removesuffix(b"\n").removesuffix(b"\r"))
        except ValueError:
            result = catalogue(None)
            result["invalid"] = ["invalid_json_or_size"]
        yield dict(line=index, **result)


if __name__ == "__main__":
    for row in screen(sys.stdin.buffer):
        print(json.dumps(row, separators=(",", ":")))
