"""Offline row review. A bounded JSON object on stdin, or a fictional demo with no arguments."""
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
from agentguild_payout_positions import compare_review, review_record

LIMIT = 4_000_000
STOP = dict(state="hold", reason="request", carries_approval=False,
            authorizes_release=False, authorizes_payment=False, authorizes_refund=False,
            authorizes_replay=False)
HEADER = "row,order,tx,index_kind,i,status,atomic\n"


def example():
    unit = dict(chain="demo", asset="ticket", unit="cent")
    receipt = dict(**unit, block="blue", tx="s", final=True, complete=True, success=True,
                   logs=[dict(block_index=12, unrelated=True),
                         dict(block_index=13, order="R", atomic=375),
                         dict(block_index=14, order="R", atomic=375)])
    book = dict(**unit, due={"R": 750}, receipts=[receipt])
    first = HEADER + "x,R,s,block,13,ok,375\ny,R,s,receipt,2,ok,375\n"
    review = dict(issuer="issuer1", decision="d1", row="x", not_before=100, expires=140,
                  scope_sha256=hashlib.sha256(b"fictional policy and parties v1").hexdigest())
    return book, first, review


def examples():
    book, first, review = example()
    record = review_record(book, first, review)
    # For this fictional demonstration only. In operation use an independently
    # retained and authenticated record. A new local digest proves no history.
    prior = record["record_sha256"]

    def result(now, when=102):
        return compare_review(book, first, now, review, retained_sha256=prior,
                              as_of=when, active=True)

    return dict(pinned=record, identical=result(first), reencoded=result(
        HEADER + "y,R,s,block,14,ok,375\nx,R,s,receipt,1,ok,375\n"),
        exchanged=result(HEADER + "x,R,s,receipt,2,ok,375\ny,R,s,block,13,ok,375\n"),
        expired=result(first, 140))


def _unique(pairs):
    d = dict(pairs)
    if len(d) != len(pairs):
        raise ValueError("duplicate key")
    return d


def _no_float(_):
    raise ValueError("integer amounts only")


def _integer(raw):
    if len(raw) > 78 or raw.startswith("-"):
        raise ValueError("integer range")
    return int(raw)


def request(mode, body):
    """Strict UTF-8 JSON. No paths, subprocesses, prompts or remote inputs."""
    try:
        if type(body) is not bytes or not 0 < len(body) <= LIMIT:
            return dict(STOP)
        d = json.loads(body.decode("utf-8"), object_pairs_hook=_unique, parse_float=_no_float,
                       parse_int=_integer, parse_constant=_no_float)
        if type(d) is not dict:
            return dict(STOP)
        base = {"snapshot", "original_text", "review"}
        if mode == "--record" and d.keys() == base:
            return review_record(d["snapshot"], d["original_text"], d["review"])
        if mode == "--compare" and d.keys() == base | {"current_text", "retained_sha256", "active", "as_of"}:
            return compare_review(**d)
    except (RecursionError, ValueError):
        pass
    return dict(STOP)


if __name__ == "__main__":
    if len(sys.argv) == 1:
        result = examples()
    elif len(sys.argv) == 2 and sys.argv[1] in ("--record", "--compare"):
        result = request(sys.argv[1], sys.stdin.buffer.read(LIMIT+1))
    else:
        result = STOP
    print(json.dumps(result, sort_keys=True, separators=(",", ":"), allow_nan=False))
    if result.get("state") == "hold":
        sys.exit(2)
