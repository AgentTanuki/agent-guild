"""Verify a fixed public set of six HYDRA-1420 observations, entirely offline.

Input is a JSON array of signed NIP-01 event objects, never commands. No keys,
authorization, contacts or current liveness checking. The public-only signature
check is variable-time and follows BIP 340. Do not use it for signing.
"""
from hashlib import sha256
from datetime import datetime, timezone
import json
import math
import re
import sys

SCHEMA = "agent-guild/heartbeat-observations/v1"
MAX = 131072
HEART = "hydra-1420-heartbeat"
STEWARD = "226573b6dc72d7bd9f26a7eaf5724e41e762cfb95e5ba84b026858da2ae15cf0"
SUCCESSOR = "89f2d414b4d0cb46ff632320d521a20ebdb4af004f990197e1e67e98694b361c"
WILL = "d822f24de5f2eadaeea01f81ae8270996403fd13b148907d1b65b4711f26ccb3"
ACK = "f57b45cad12e56b731458b131a699a8b708327fd053695486fe5ad9dd32d101e"
PRIOR = "ac366dfe70aeee42064cea7923d79626a2ca6ce6e79b12d84350c8a46bb0d07f"
FIRST = "2243a035f6d46f5faaffc1f121e58e5d7fe5bddfc14dd698610e7a1c533cb23f"
DRILL = "4f39173d4da9416d303e06269da243cc7239876eb7440751b8e32e7c5a038222"
SECOND = "c73d9c8d5d069e808410c3272a09b0c459745a45f207d9be8e2c99288b5df65e"
EXPECTED = {
    WILL: (STEWARD, "hydra-1420-will", "HYDRA-1420-WILL/1"),
    ACK: (SUCCESSOR, "hydra-1420-will-accept", "HYDRA-1420-WILL-ACCEPT/1"),
    PRIOR: (STEWARD, HEART, "HYDRA-1420-HEARTBEAT/1"),
    FIRST: (SUCCESSOR, HEART, "HYDRA-1420-HEARTBEAT/1"),
    DRILL: (SUCCESSOR, "hydra-1420-succession-drill-387818a8ead41f5c", "HYDRA-1420-SUCCESSION-DRILL/1"),
    SECOND: (SUCCESSOR, HEART, "HYDRA-1420-HEARTBEAT/1"),
}


def require(ok, error):
    if not ok:
        raise ValueError(error)


def sha(raw):
    return sha256(raw).hexdigest()


def unique(pairs):
    require(len(pairs) == len(dict(pairs)), "duplicate")
    return dict(pairs)


def finite(x):
    y = float(x)
    require(math.isfinite(y), "nonfinite")
    return y


def load(raw):
    return json.loads(raw, object_pairs_hook=unique, parse_constant=finite, parse_float=finite)


MOD = 2**256 - 2**32 - 977
ORDER = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
G = (0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798,
     0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8)


def lift(x):
    if not 0 <= x < MOD:
        return None
    c = (x**3 + 7) % MOD
    y = pow(c, (MOD + 1) // 4, MOD)
    if y * y % MOD != c:
        return None
    return x, MOD - y if y % 2 else y


def add(a, b):
    if a is None:
        return b
    if b is None:
        return a
    x, y = a
    u, v = b
    if x == u:
        if (y + v) % MOD == 0:
            return None
        m = 3 * x * x * pow(2 * y, -1, MOD) % MOD
    else:
        m = (v - y) * pow(u - x, -1, MOD) % MOD
    z = (m * m - x - u) % MOD
    return z, (m * (x - z) - y) % MOD


def verify(public, message, sig):
    if len(public) != 32 or len(sig) != 64:
        return False
    p = lift(int.from_bytes(public, "big"))
    rx = int.from_bytes(sig[:32], "big")
    s = int.from_bytes(sig[32:], "big")
    if p is None or s >= ORDER or rx >= MOD:
        return False
    tag = sha256(b"BIP0340/challenge").digest()
    e = int.from_bytes(sha256(tag + tag + sig[:32] + public + message).digest(), "big") % ORDER
    # Public inputs only. Check R = sG - eP, even Y and the claimed X.
    negative = p[0], -p[1] % MOD
    options = (None, G, negative, add(G, negative))
    result = None
    for i in range(255, -1, -1):
        digit = (s >> i & 1) + 2 * (e >> i & 1)
        result = add(add(result, result), options[digit])
    return result is not None and result[0] == rx and not result[1] % 2


def event_id(d):
    pub, at, kind, tags, body = [d[k] for k in ("pubkey", "created_at", "kind", "tags", "content")]
    require(type(pub) is str and re.fullmatch("[0-9a-f]{64}", pub) and
            type(at) is int and 0 < at < 2**53 and type(kind) is int and 0 <= kind < 65536 and
            type(tags) is list and len(tags) < 128 and all(type(r) is list and 1 <= len(r) < 128 and
            all(type(x) is str for x in r) for r in tags) and type(body) is str and
            len(body.encode()) < 64000, "event fields")
    buf = json.dumps([0, pub, at, kind, tags, body], ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return sha(buf.encode("utf-8"))


def signed(d):
    require(type(d["sig"]) is str and re.fullmatch("[0-9a-f]{128}", d["sig"]), "signature")
    ident = event_id(d)
    require(d["id"] == ident, "event identifier")
    require(verify(bytes.fromhex(d["pubkey"]), bytes.fromhex(ident), bytes.fromhex(d["sig"])), "signature")
    return ident


def check(raw):
    require(type(raw) is bytes and len(raw) <= MAX, "size")
    items = load(raw.decode("utf-8"))
    require(type(items) is list and 1 <= len(items) <= 36, "shape")
    found = {}
    for obj in items:
        require(type(obj) is dict and set(obj) == set("id kind sig pubkey tags created_at content".split()),
                "envelope")
        ident = obj["id"]
        require(type(ident) is str and ident in EXPECTED, "unknown")
        require(obj == found.setdefault(ident, obj), "different_copies")
        # Check every copy. Equality in Python can conflate booleans with integers.
        require(signed(obj) == ident, "event")
    data = {}
    for ident, obj in found.items():
        author, label, protocol = EXPECTED[ident]
        tags = [tag for tag in obj["tags"] if tag[0] == "d"]
        require(obj["kind"] == 30078 and obj["pubkey"] == author and tags == [["d", label]], "address")
        d = load(obj["content"])
        require(d["protocol"] == protocol, "protocol")
        if ident in (FIRST, SECOND, PRIOR, DRILL):
            key = "drill_sha256" if ident == DRILL else "beat_sha256"
            content = {k: v for k, v in d.items() if k != key}
            normalized = json.dumps(content, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
            require(sha(normalized.encode("utf-8")) == d[key], "inner_digest")
        data[ident] = d
    return found, data


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat().replace("+00:00", "Z")


def compare(events, data):
    w, a, old, first, trial, last = (data[h] for h in EXPECTED)
    require(w["successor_pubkey"] == a["successor_pubkey"] == SUCCESSOR and
            w["steward_pubkey"] == a["steward_pubkey"] == STEWARD and
            a["accepts_will_event"] == trial["accept"]["accepts_will_event"] == trial["will"]["event_id"] == WILL and
            trial["accept"]["event_id"] == ACK and
            [x for x in events[ACK]["tags"] if x[0] == "e"] == [["e", WILL]], "reference")
    require(trial["successor"]["first_beat"]["event_id"] == FIRST and
            trial["successor"]["first_beat"]["beat_sha256"] == first["beat_sha256"] and
            w["duty"]["d_tag"] == trial["d_tag"] == HEART and
            w["trigger"] == trial["trigger"] and trial["successor"]["pubkey"] == SUCCESSOR and
            trial["steward_before"]["pubkey"] == STEWARD, "drill")
    times = [events[x]["created_at"] for x in EXPECTED]
    require(all(x < y for x, y in zip(times, times[1:])), "order")
    require([w["issued_utc"], a["accepted_utc"], old["beat_utc"], first["beat_utc"],
             trial["observed_utc"], last["beat_utc"]] == [iso(v) for v in times], "timestamps")
    require([v["now_epoch"] for v in (old, first, last)] == [times[i] for i in (2, 3, 5)], "heartbeat_times")
    duty = w["duty"]
    gap = times[5] - times[3]
    cadence = [int(s["interval_hours"] * 3600) for s in (duty, old, first, last)]
    lifetime = [int(s["ttl_seconds"]) for s in (duty, old, first, last)]
    return dict(observed_signed_successor_activity=True,
                will_has_named_duty=True,
                will_event_link_matches=True,
                acceptance_scope_type=type(a["scope"]).__name__,
                explicit_accepted_schedule=("interval_hours" in a or "duty" in a),
                trigger_as_declared=w["trigger"]["missed_beats"],
                heartbeat_sequences=[old["seq"], first["seq"], last["seq"]],
                time_fields_in_order=["will_duty", "steward_observation", "successor_1", "successor_2"],
                intervals_s=cadence, validity_s=lifetime,
                earlier_beat_utc=first["beat_utc"], later_beat_utc=last["beat_utc"],
                signed_gap_s=gap, longer_than_first_interval=gap > cadence[2],
                shorter_than_first_validity=gap < lifetime[2],
                both_match_will_interval=cadence[0] == cadence[2] == cadence[3],
                previous_digest_links_first=last["previous_beat_sha256"] == first["beat_sha256"],
                later_tool_digest_present=bool(last["tool_sha256"]),
                source_claimed_missed=trial["steward_before"]["missed_beats"],
                missed_independently_reproduced=False,
                all_scheduled_beats_seen=None, execution_authority=None)


def review(raw):
    out = dict(schema=SCHEMA, decision="hold", authorized_actions=[], current_liveness=None,
               schedule_compliance=None, authority_verified=False)
    try:
        events, data = check(raw)
        missing = [name for name in EXPECTED if name not in events]
        if missing:
            return dict(out, reason="incomplete", verified=len(events), missing=missing)
        return dict(out, reason="fixed_sample_only", verified=len(events), observations=compare(events, data))
    except (TypeError, IndexError, KeyError, ValueError, OverflowError, RecursionError):
        return dict(out, reason="invalid_input")


if __name__ == "__main__":
    payload = sys.stdin.buffer.read(MAX + 1) if len(sys.argv) == 1 else b""
    print(json.dumps(review(payload), sort_keys=True, separators=(",", ":")))
