"""One local JSON request on standard input. No wallet support. Use --demo for synthetic data."""
import base64
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import sys

from sdk import agentguild_buyer as buyer

LIMIT = 3 * 1024 * 1024
MAX_EXPORT = 2 * 1024 * 1024


def canonical(x):
    return json.dumps(x, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def hold():
    return dict(state="hold", reason="invalid_local_input", authorizes_payment=False,
                authorizes_replay=False, establishes_safety=False)


def clock(bounds):
    if type(bounds) is not list or len(bounds) != 2:
        raise ValueError("clock")
    return tuple(buyer._instant(t) for t in bounds)


def invoke(raw):
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= LIMIT:
            return hold()
        x = json.loads(raw.decode("utf-8"), object_pairs_hook=buyer._unique,
                       parse_constant=buyer._invalid, parse_float=buyer._invalid)
        if type(x) is not dict:
            return hold()
        fields = {"operation", "clock", "policy"}
        params = x["policy"]
        pair = clock(x["clock"])
        if x["operation"] == "screen" and set(x) == fields | {"prior", "preview", "payment_required"}:
            return buyer.screen(params, prior=x["prior"], preview=canonical(x["preview"]),
                                clock=pair, payment_required=x["payment_required"])
        if x["operation"] not in ("observe", "review"):
            return hold()
        body = base64.b64decode(x["export_b64"], validate=True)
        if (not 0 < len(body) <= MAX_EXPORT or
                base64.b64encode(body).decode() != x["export_b64"]):
            return hold()
        fields.add("export_b64")
        if x["operation"] == "observe" and set(x) == fields:
            local = buyer.receipt(params, raw=body, observed=pair)
            return dict(state="hold", reason="observation_only", saved=local,
                        receipt_id=buyer.receipt_id(local), authorizes_payment=False,
                        authorizes_replay=False, establishes_safety=False)
        if x["operation"] == "review" and set(x) == fields | {"saved", "expected_receipt_id"}:
            return buyer.review(params, raw=body, saved=x["saved"],
                                expected_receipt_id=x["expected_receipt_id"], clock=pair)
        return hold()
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
        return hold()


def demo():
    fixture = json.loads(Path(__file__).with_name("local-example.json").read_bytes())
    if fixture["synthetic"] is not True:
        raise ValueError("synthetic fixture only")
    now = datetime.fromisoformat(fixture["clock"])
    t = now.isoformat()
    next_t = (now + timedelta(seconds=1)).isoformat()
    policy = dict(fixture["pins"], order_sha256=hashlib.sha256(b"example/1").hexdigest(),
                  pay_to="0x" + "12" * 20, max_atomic=50000, max_age_seconds=95*3600)
    params = dict(policy=policy, export_b64=base64.b64encode(canonical(fixture["export"])).decode())
    first = invoke(canonical(dict(params, operation="observe", clock=[t,t])))
    # In this demo only, the identifier travels in the same process as the bytes.
    query = dict(params, operation="review", saved=first["saved"], expected_receipt_id=first["receipt_id"])
    then = invoke(canonical(dict(query, clock=[t,t])))
    now_use = invoke(canonical(dict(query, clock=[next_t,next_t])))
    forged = dict(first["saved"], earliest=next_t, latest=next_t)
    mismatch = invoke(canonical(dict(query, saved=forged, clock=[next_t,next_t])))
    return dict(synthetic=True, original=then, one_second_later=now_use, replaced_time=mismatch,
                fee_atomic="0", network_requests=0)


if __name__ == "__main__":
    args = sys.argv[1:]
    try:
        if args == ["--demo"]:
            result = demo()
        elif args == ["--json"]:
            result = invoke(sys.stdin.buffer.read(LIMIT + 1))
        else:
            result = hold()
        print(canonical(result).decode())
    except (OSError, TypeError, ValueError, KeyError, RecursionError):
        print(canonical(hold()).decode())
        sys.exit(1)
