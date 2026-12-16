"""Reconcile normalized transfer reports *before* filtering by destination.

No network, storage, key or wallet. The caller freezes a manifest by a trusted
route. A matching digest binds bytes to that choice, not the truth of reports.
"""
from collections import defaultdict
from hashlib import sha256
import json
import re


LIMIT = 1_048_576
MAX_ROWS = 4096
SCHEMA = "agent-guild/event-observations/v1"
IDENTIFIER = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,95}")
DIGEST = re.compile(r"[a-f0-9]{64}")
UNITS = re.compile(r"[1-9][0-9]{0,23}")
ROW = "chain tx log token direction destination status units"


class Hold(ValueError):
    pass


def need(ok, why):
    if not ok:
        raise Hold(why)


def unique(items):
    obj = dict(items)
    need(len(items) == len(obj), "duplicate_field")
    return obj


def integer(text):
    need(len(text) < 17, "integer_size")
    return int(text)


def invalid(_):
    raise Hold("unsupported_number")


def canon(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def digest(value):
    return sha256(canon(value)).hexdigest()


def fields(obj, keys):
    need(type(obj) is dict and set(obj) == set(keys.split()), "shape")


def label(s):
    return type(s) is str and IDENTIFIER.fullmatch(s) is not None


def number(x):
    return type(x) is int and 0 <= x <= 2**53 - 1


def validate_row(row):
    fields(row, ROW)
    need(number(row["chain"]) and row["chain"] > 0 and number(row["log"])
         and label(row["tx"]), "event_identity")
    # Never let an unparsable identity or malformed field disappear as an
    # irrelevant transfer. A caller may have preferred the other copy.
    need(label(row["token"]) and label(row["destination"])
         and row["direction"] in ("in", "out")
         and row["status"] in ("final", "pending", "removed")
         and type(row["units"]) is str and UNITS.fullmatch(row["units"]), "event_fields")


def packet_digest(rows):
    """Digest the unordered set of facts in one part. Exact repeats add no vote."""
    need(type(rows) is list and len(rows) <= MAX_ROWS, "rows")
    for row in rows:
        validate_row(row)
    return digest(sorted(set(digest(row) for row in rows)))


def collect(doc, pin):
    fields(doc, "manifest packets")
    m = doc["manifest"]
    fields(m, "schema run chain token direction destination mode parts")
    need(m["schema"] == SCHEMA and label(m["run"]) and number(m["chain"]) and m["chain"] == 8453
         and m["token"] == "USDC" and m["direction"] == "in" and label(m["destination"])
         and m["mode"] in ("partitions", "replicas"), "scope")
    expected = m["parts"]
    need(type(expected) is dict and 1 <= len(expected) <= 32 and
         all(label(k) and type(v) is str and DIGEST.fullmatch(v) for k, v in expected.items()), "parts")
    need(m["mode"] != "replicas" or len(expected) >= 2, "replicas")
    need(type(pin) is str and DIGEST.fullmatch(pin) and digest(m) == pin, "wrong_manifest")
    packets = doc["packets"]
    need(type(packets) is list and len(packets) <= 64, "packets")
    sources = set()
    claims = defaultdict(set)
    owners = defaultdict(set)
    n = 0
    for p in packets:
        fields(p, "run part rows")
        part = p["part"]
        need(p["run"] == m["run"] and label(part) and part in expected, "wrong_packet")
        rows = p["rows"]
        need(type(rows) is list and n + len(rows) <= MAX_ROWS, "rows")
        n += len(rows)
        need(packet_digest(rows) == expected[part], "changed_part")
        if part in sources:
            continue
        sources.add(part)
        for row in rows:
            key = row["chain"], row["tx"], row["log"]
            claims[key].add(tuple(row[k] for k in ("token", "direction", "destination", "status", "units")))
            owners[key].add(part)
    return m, claims, owners, sorted(set(expected) - sources)


def review(raw, pin):
    """Local diagnostic totals only. Nothing returned authorizes a transaction."""
    base = dict(schema="agent-guild/event-review/v1", decision="hold",
                authorized_actions=[], settlement_confirmed=False,
                bookable_units=None, provisional_can_decrease=True,
                visible=[], held=[], provisional_units=None, final_units=None)
    try:
        need(type(raw) is bytes and 0 < len(raw) <= LIMIT, "input_size")
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=unique,
                         parse_int=integer, parse_float=invalid, parse_constant=invalid)
        m, claims, owners, missing = collect(doc, pin)
        target = m["token"], m["direction"], m["destination"]
        visible, held = [], []
        total = 0
        for (chain, tx, log), variants in sorted(claims.items()):
            # Form the complete group before asking whether *any* copy
            # belongs to the target scope. Foreign-only events do not net.
            if chain != m["chain"] or not any(v[:3] == target for v in variants):
                continue
            event = dict(chain=chain, tx=tx, log=log)
            if len(variants) > 1:
                keys = ("token", "direction", "destination", "status", "units")
                changed = [k for i, k in enumerate(keys) if len({v[i] for v in variants}) > 1]
                held.append(dict(event, reason="conflicting_copies", fields=changed))
                continue
            fact, = variants
            if fact[3] != "final":
                held.append(dict(event, reason="not_final"))
            elif m["mode"] == "replicas" and owners[(chain, tx, log)] != set(m["parts"]):
                held.append(dict(event, reason="missing_replica"))
            else:
                visible.append(dict(event, units=fact[4]))
                total += int(fact[4])
        reason = ("missing_parts" if missing else "held_events" if held else
                  "no_matching_events" if not visible else "reports_consistent")
        # An empty scope is not a zero receipt. A subtotal is the sum of the
        # visible reports only. It can decrease as other partitions arrive.
        base.update(reason=reason, visible=visible, held=held, missing_parts=missing,
                    provisional_units=str(total) if visible else None,
                    final_units=str(total) if reason == "reports_consistent" else None,
                    manifest_sha256=pin)
    except Hold as err:
        base["reason"] = str(err)
    except (ValueError, TypeError, OverflowError, UnicodeError, RecursionError):
        base["reason"] = "malformed"
    return base
