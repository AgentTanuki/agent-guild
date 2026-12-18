"""Turn independently numbered worker receipts into one redacted, local review.

This program cannot authenticate bindings or verify payment, fulfillment or authority.
It only joins observations already bound by a trusted coordinator. Standard library.
"""
from collections import defaultdict
import json
import re
import sys


MAX_BYTES = 192 * 1024
MAX_NUMBER = 2**53 - 1
CHAIN = "eip155:8453"
ASSET = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
REFS = ("purchase", "terms", "authorization", "transfer")
FLAGS = {
    "settlement": ("unknown", "pending", "consumed", "confirmed", "unused_after_expiry"),
    "response_state": ("unspecified", "no_http_status", "accepted_pending", "request_error",
                       "server_error", "empty_body"),
    "job_lookup": ("unspecified", "task_id", "client_key", "unavailable", "inconclusive", "conflict"),
    "status_fee": ("unspecified", "unknown", "may_charge", "verified_free"),
    "refund_state": ("unspecified", "reported", "wallet_pending", "account_credit",
                     "unused_balance", "wallet_transfer"),
}
NEEDED = {"purchase", "terms", "authorization", "settlement", "delivered"}
SWITCHES = {"delivered", "original_retained", "seller_replay_verified"}
ALLOWED = NEEDED | set(FLAGS) | SWITCHES | {"transfer"}
DENIALS = ("payment_proven", "delivery_proven", "authorizes_payment", "authorizes_replay")
EVENT_KEYS = set(DENIALS) | {"status", "network", "asset", "transaction", "block_number",
                            "block_hash", "authorization_log_index", "transfer_log_index",
                            "finalized_through"}


class Stop(ValueError):
    pass


def check(ok, reason):
    if not ok:
        raise Stop(reason)


def number(x, start=1, end=MAX_NUMBER):
    return type(x) is int and start <= x <= end


def handle(x):
    check(type(x) is str and re.fullmatch("[0-9a-f]{32}", x) and x != "0" * 32,
          "invalid_local_handle")
    return x


def nonzero_hash(x):
    check(type(x) is str and re.fullmatch("0x[0-9a-fA-F]{64}", x) and int(x, 16),
          "invalid_locator")
    return x.lower()


def bind(index, key, value, reason):
    check(index.setdefault(key, value) == value, reason)


class Events:
    """Only direct Base USDC observations of the kind returned by locate_transfer."""
    def __init__(self):
        self.height = {}
        self.block = {}
        self.transaction = {}
        self.log = {}

    def observe(self, row):
        check(type(row) is dict and set(row) == EVENT_KEYS and
              row["status"] == "matched_finalized_transfer" and
              all(row[k] is False for k in DENIALS), "invalid_locator")
        check(row["network"] == CHAIN and type(row["asset"]) is str and
              row["asset"].isascii() and row["asset"].lower() == ASSET, "unsupported_asset")
        tx = nonzero_hash(row["transaction"])
        block = nonzero_hash(row["block_hash"])
        height, final = row["block_number"], row["finalized_through"]
        check(number(height) and number(final) and final >= height, "unfinalized")
        auth, transfer = row["authorization_log_index"], row["transfer_log_index"]
        check(number(auth, 0) and number(transfer) and transfer == auth + 1, "invalid_log_pair")
        bind(self.height, height, block, "block_conflict")
        bind(self.block, block, height, "block_conflict")
        # This locator admits one direct authorization and transfer per transaction.
        # Two different log pairs for that transaction exceed this contract.
        bind(self.transaction, tx, (block, auth, transfer), "transaction_conflict")
        for i in (auth, transfer):
            bind(self.log, (block, i), tx, "event_conflict")
        # The observation horizon can advance without changing an event.
        return CHAIN, ASSET, tx, transfer


def validate_attempt(row):
    check(type(row) is dict and NEEDED <= set(row) <= ALLOWED, "invalid_attempt")
    check(all(type(row[k]) is bool for k in SWITCHES if k in row), "invalid_attempt")
    for field in REFS:
        if field in row:
            check(number(row[field], end=32), "invalid_label")
    for field, options in FLAGS.items():
        if field in row:
            check(type(row[field]) is str and row[field] in options, "invalid_state")
    check((row["settlement"] == "confirmed") == ("transfer" in row), "ambiguous_settlement")


def keyed(rows, expected, limit):
    check(type(rows) is list and 1 <= len(rows) <= limit, "batch_count")
    result = {}
    for row in rows:
        check(type(row) is dict and set(row) == expected, "invalid_scope")
        source = handle(row["source"])
        check(source not in result, "duplicate_scope")
        result[source] = row
    return result


def bindings_for(rows, book, events):
    result = {}
    for field in REFS:
        local = {str(r[field]) for r in rows if field in r}
        values = book[field]
        check(type(values) is dict and set(values) == local, "incomplete_binding")
        table = {key: events.observe(v) if field == "transfer" else handle(v)
                 for key, v in values.items()}
        check(len(set(table.values())) == len(table), "local_alias_conflict")
        result[field] = table
    return result


def shared_rows(rows):
    # Numbers here belong to the newly formed batch. Return row positions, never raw IDs.
    seen = {k: defaultdict(list) for k in ("authorization", "transfer")}
    purchases = defaultdict(list)
    for i, row in enumerate(rows, 1):
        purchases[row["purchase"]].append(i)
        for k in seen:
            if k in row:
                seen[k][row[k]].append(i)
    review = []
    for kind, index in seen.items():
        for positions in index.values():
            if len({rows[i-1]["purchase"] for i in positions}) > 1:
                review.append({"reason": "shared_" + kind, "rows": positions})
    for positions in purchases.values():
        for key in ("terms", "authorization", "transfer"):
            if len({rows[i-1][key] for i in positions if key in rows[i-1]}) > 1:
                review.append({"reason": "different_" + key, "rows": positions})
    return review


def sections(batches, trusted, *, offline=False):
    """Validate the entire input before releasing even one remapped row."""
    max_batches = 128 if offline else 32
    max_attempts = 4096 if offline else 32
    incoming = keyed(batches, {"source", "attempts"}, max_batches)
    books = keyed(trusted, {"source", *REFS}, max_batches)
    check(set(incoming) == set(books), "missing_scope")
    counters = {k: {} for k in REFS}
    events = Events()
    parts, total = [], 0
    for slot, (source, batch) in enumerate(incoming.items(), 1):
        observations = batch["attempts"]
        check(type(observations) is list and 1 <= len(observations) <= 32, "batch_size")
        total += len(observations)
        check(total <= max_attempts, "batch_size")
        for item in observations:
            validate_attempt(item)
        lookup = bindings_for(observations, books[source], events)
        rows, links = [], {col: {} for col in REFS}
        for item in observations:
            result = dict(item)
            for field in REFS:
                if field in item:
                    old = str(item[field])
                    table = counters[field]
                    links[field][old] = table.setdefault(lookup[field][old], len(table) + 1)
            if not result["delivered"] and result.get("status_fee", "unspecified") == "unspecified":
                result["status_fee"] = "unknown"
            rows.append(result)
        parts.append({"slot": slot, "links": links, "attempts": rows})
    return parts


def align(batches, trusted):
    """Create one bounded API batch using an independent, trusted local journal."""
    rows = []
    for part in sections(batches, trusted):
        for row in part["attempts"]:
            rows.append({k: part["links"][k][str(v)] if k in REFS else v for k, v in row.items()})
    return rows


def unique(pairs):
    obj = dict(pairs)
    check(len(obj) == len(pairs), "duplicate_key")
    return obj


def reject_number(_):
    raise Stop("invalid_number")


def denied():
    return {k: False for k in (*DENIALS, "authorizes_status_read", "authorizes_remote_call")}


def document(raw, limit):
    check(type(raw) is bytes and 1 <= len(raw) <= limit, "input_size")
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique,
                      parse_float=reject_number, parse_constant=reject_number)
    check(type(data) is dict and set(data) == {"batches", "trusted"}, "invalid_document")
    return data


def review(raw):
    """Return a local comparison or one fixed reason. Never emit partial rows on failure."""
    try:
        data = document(raw, MAX_BYTES)
        rows = align(data["batches"], data["trusted"])
        return dict(status="review", payload={"attempts": rows}, conflicts=shared_rows(rows), **denied())
    except Stop as exc:
        return dict(status="hold", reason=str(exc), **denied())
    except (ValueError, OverflowError, RecursionError):
        return dict(status="hold", reason="invalid_document", **denied())


def main():
    if sys.argv[1:]:
        return 2
    result = review(sys.stdin.buffer.read(MAX_BYTES + 1))
    print(json.dumps(result, separators=(",", ":")))
    return 0 if result["status"] == "review" else 2


if __name__ == "__main__":
    raise SystemExit(main())
