"""Classify a saved seller response locally. No network, storage or authority.

Use the actual HTTP status and a profile chosen from the original request.
Do not infer a profile or the status from the response body. Labels describe
a seller claim only. They never release a payment, a job, a retry or a read.
"""
import json
import math
import sys

LIMIT = 1_048_576
PROFILES = ("shop_buy", "shop_status", "invoice_pay", "invoice_status", "verdict")
CONTRACT = "agent-guild/delivery-state/v1"


def _summary(label):
    return {
        "contract": CONTRACT,
        "observation": label,
        "decision": "hold",
        "needs": {
            "payment_accepted": "original_invoice_status",
            "delivery_pending": "original_job_status",
            "result_reported": "independent_result_and_payment_checks",
            "delivery_exception": "original_delivery_record",
            "conflict": "compare_original_records",
            "inconclusive": "original_response_or_status",
            "invalid": "valid_local_input",
        }[label],
        "payment_verified": False,
        "delivery_verified": False,
        "authorized_actions": [],
    }


def _clear(d):
    return all(d.get(k) is None for k in ("error", "errorCode", "failure"))


def _shop(profile, code, d):
    if d.get("protocol") != "x402" or type(d.get("terminal")) is not bool:
        return "inconclusive"
    state, end, evidence = d.get("deliveryStatus"), d["terminal"], d.get("delivery")
    if d.get("accepted", True) is not True or d.get("success", True) is not True:
        return "conflict"
    if d.get("paymentStatus") != "settled" or "delivery" not in d:
        return "inconclusive"
    if code == 202 and state == "pending" and not end and evidence is None:
        return "delivery_pending"
    if code == 200 and end and state in ("failed", "paid_not_delivered"):
        if type(evidence) is dict and (evidence.get("success") is True or evidence.get("status") == "delivered"):
            return "conflict"
        return "delivery_exception"
    if code != 200 or not end or state != "delivered":
        return "conflict"
    if type(evidence) is not dict or not _clear(evidence):
        return "conflict"
    if profile == "shop_buy":
        response = evidence.get("response")
        if not (evidence.get("success") is True and evidence.get("retryable") is False
                and type(response) is dict and response.get("ok") is True and _clear(response)
                and evidence.get("status", "delivered") == "delivered"):
            return "conflict"
    elif (evidence.get("status") != "delivered" or evidence.get("success", True) is not True
          or evidence.get("retryable", False) is not False):
        return "conflict"
    return "result_reported"


def _classify(profile, code, d):
    if (type(profile) is not str or profile not in PROFILES or type(code) is not int
            or not 100 <= code <= 599 or type(d) is not dict):
        return "invalid"
    if code == 409:
        return "conflict"
    if code not in (200, 202):
        return "inconclusive"
    if not _clear(d) or d.get("success", True) is not True:
        return "conflict"
    if profile in ("shop_buy", "shop_status"):
        return _shop(profile, code, d)
    if profile == "invoice_pay":
        if d.get("accepted") is True:
            if d.get("status") in ("failed", "rejected", "refunded"):
                return "conflict"
            return "payment_accepted"
        return "inconclusive"
    if code != 200:
        return "inconclusive"
    if d.get("terminal", True) is not True or d.get("accepted", True) is not True:
        return "conflict"
    if profile == "invoice_status":
        if d.get("status") == "complete" and d.get("delivery_status") == "all_delivered":
            return "result_reported"
        return "inconclusive"
    payment, result = d.get("payment"), d.get("result")
    if (d.get("status") == "paid" and type(payment) is dict and _clear(payment)
            and payment.get("status") == "paid" and type(result) is dict and result
            and _clear(result) and result.get("success", True) is True):
        return "result_reported"
    return "inconclusive"


def inspect_reply(profile, code, body):
    """Local parsed JSON only. Prefer inspect_bytes to reject duplicate keys."""
    return _summary(_classify(profile, code, body))


def _object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate key")
        value[key] = item
    return value


def _integer(text):
    if len(text) > 128:
        raise ValueError("integer")
    return int(text)


def _number(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("non-finite")
    return value


def _load(blob):
    if type(blob) is not bytes or not 0 < len(blob) <= LIMIT:
        raise ValueError("size")
    obj = json.loads(blob.decode("utf-8"), object_pairs_hook=_object,
                     parse_constant=_number, parse_float=_number, parse_int=_integer)
    json.dumps(obj, ensure_ascii=False, allow_nan=False).encode("utf-8")
    return obj


def inspect_bytes(profile, code, blob):
    """Read one local JSON response. No raw values are returned."""
    try:
        return inspect_reply(profile, code, _load(blob))
    except (ValueError, RecursionError, OverflowError):
        return _summary("invalid")


def main():
    try:
        row = _load(sys.stdin.buffer.read(LIMIT+1))
        if type(row) is not dict or set(row) != {"profile", "http", "body"} or len(sys.argv) != 1:
            raise ValueError("input")
        result = inspect_reply(row["profile"], row["http"], row["body"])
    except (ValueError, RecursionError, OverflowError, OSError):
        result = _summary("invalid")
    print(json.dumps(result, separators=(",", ":")))
    return 2 if result["observation"] == "invalid" else 0


if __name__ == "__main__":
    raise SystemExit(main())
