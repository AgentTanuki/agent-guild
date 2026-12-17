"""Read one ASCII JSON object from standard input. Write one hold record."""
from pathlib import Path
import json
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
import agentguild_threshold_queries as T

MAX = 1048576
BASE = {"plan", "events", "target", "eligible", "threshold", "context_sha256"}
BOTH = {"index", "known"}
REVIEW = {"offers", "fee_cap", "question_sha256"}
ANSWER = {"answers", "request_sha256"}


def reject(*_):
    raise ValueError("invalid_request")


def number(value):
    if len(value) > 9 or not value.isdigit():
        reject()
    return int(value)


def unique(pairs):
    if len(dict(pairs)) != len(pairs):
        reject()
    return dict(pairs)


def parse(raw):
    if type(raw) is not bytes or len(raw) > MAX:
        reject()
    obj = json.loads(raw.decode("ascii"), object_pairs_hook=unique, parse_int=number,
                     parse_float=reject, parse_constant=reject)
    if type(obj) is not dict:
        reject()
    mode = obj.pop("mode", None)
    required, optional = BASE, BOTH
    if mode == "review":
        required, optional = BASE | REVIEW, BOTH | ANSWER
    elif mode != "question":
        reject()
    if not required <= obj.keys() <= required | optional:
        reject()
    for key in ("plan", "events", "index"):
        if key in obj:
            if type(obj[key]) is not str:
                reject()
            obj[key] = obj[key].encode("ascii")
    if any(obj[k] is None for k in obj):
        reject()
    if mode == "question":
        return dict(version=T.VERSION, decision="hold", authorized_actions=[],
                    reason="question_only", question_sha256=T.question(**obj))
    return T.review(**obj)


def run(raw):
    try:
        return parse(raw)
    except (ValueError, RecursionError):
        return dict(version=T.VERSION, decision="hold", authorized_actions=[], reason="invalid_request")


if __name__ == "__main__":
    data = sys.stdin.buffer.read(MAX + 1) if len(sys.argv) == 1 else b""
    print(json.dumps(run(data), separators=(",", ":"), sort_keys=True))
