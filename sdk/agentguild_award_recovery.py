"""Read-only reconciliation for a previously pinned full prize on Solana.

Offline Python 3.10+. The caller supplies two separately obtained finalized RPC
observations and a trusted award. Signatures cover the transaction, not the RPC
reports of its effects. No request, transaction construction or signing methods.
"""
import base64
from hashlib import sha256
import json
import re
import sqlite3

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from eth_utils import keccak

GENESIS = "5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d"
PROGRAM = "sHC7T46CaBxEdRZjZCVX5D1o9cyomsr4oUA1bHH2MDd"
MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
TOKEN = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
ATA = "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL"
COMPUTE = "ComputeBudget111111111111111111111111111111"
CONFIG = "B6Zuh2vXHEVNBwr3bsndJdD9Z6e54TQVhjJj5GRUpfTC"
EVENT = "FV9hAJBXtYcTSCbKEXdLGTpPxYq3ZSCufeaqwDTJ1KGN"
AUX = "L2TExMFKdjpN9kozasaurPirfHy9P8sbXoAN1qA3S95"
ABC = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
MAX = 2**64-1
NO = dict(authorizes_signature=False, authorizes_payment=False, authorizes_retry=False,
          proves_earnings=False)
FIELDS = {"genesis", "program", "mint", "escrow", "vault", "compliance", "worker",
          "payout_root", "gross_usdc", "from_slot", "through_slot"}


class _Stop(ValueError):
    pass


def _need(ok, why):
    if not ok:
        raise _Stop(why)


def _object(pairs):
    d = dict(pairs)
    _need(len(d) == len(pairs), "duplicate_json_key")
    return d


def _reject(value):
    raise _Stop("invalid_json_number")


def _parse(raw):
    _need(type(raw) is bytes and 0 < len(raw) <= 262144, "input_size")
    d = json.loads(raw.decode("utf-8"), object_pairs_hook=_object, parse_constant=_reject)
    _need(type(d) is dict, "object_required")
    return d


def _u(n):
    _need(type(n) is int and 0 <= n <= MAX, "unsigned_integer")
    return n


def _amount(s):
    _need(type(s) is str and re.fullmatch("0|[1-9][0-9]{0,19}", s), "base_units")
    return _u(int(s))


def _b58(s, width=None):
    _need(type(s) is str and 1 <= len(s) <= (2*width if width else 180), "base58")
    n = 0
    for c in s:
        n = n * 58 + ABC.index(c)
    data = bytes(len(s)-len(s.lstrip("1"))) + n.to_bytes((n.bit_length()+7)//8, "big")
    _need(width is None or len(data) == width, "base58_width")
    return data


def _key(s):
    return _b58(s, 32)


def _expected(blob):
    e = _parse(blob)
    _need(e.keys() == FIELDS and (e["genesis"], e["program"], e["mint"]) ==
          (GENESIS, PROGRAM, MINT), "award_context")
    accounts = [_key(e[k]) for k in ("vault", "worker", "escrow", "compliance")]
    _need(len(set(accounts)) == 4 and bytes(32) not in accounts, "award_accounts")
    _need(re.fullmatch("[0-9a-f]{64}", e["payout_root"]) and
          e["payout_root"] != "0"*64 and _amount(e["gross_usdc"]) > 0, "award")
    _need(0 < _u(e["from_slot"]) <= _u(e["through_slot"]), "slot_range")
    return e


class _Frame:
    def __init__(self, wire):
        self.data, self.offset = wire, 0

    def read(self, n):
        pos = self.offset
        self.offset += n
        _need(self.offset <= len(self.data), "truncated")
        return self.data[pos:self.offset]

    def byte(self):
        return self.read(1)[0]

    def count(self):
        result = 0
        for i in range(3):
            b = self.byte()
            _need((i == 0 or b != 0) and (i < 2 or b < 4), "compact_length")
            result |= (b & 127) << (7*i)
            if b < 128:
                return result
        raise _Stop("compact_length")

    def vector(self):
        return self.read(self.count())


def _decode(result, signature):
    raw, kind = result["transaction"]
    _need(kind == "base64" and type(raw) is str and len(raw) <= 1644, "encoding")
    data = base64.b64decode(raw, validate=True)
    _need(len(data) <= 1232 and base64.b64encode(data).decode() == raw, "wire")
    f = _Frame(data)
    n = f.count()
    _need(n in (2, 3), "signer_count")
    sigs = [f.read(64) for _ in range(n)]
    _need(sigs[0] == signature, "transaction_id")
    message = data[f.offset:]
    _need(result["version"] == "legacy" and f.byte() == n, "legacy_only")
    readonly, other, count = f.byte(), f.byte(), f.count()
    _need(readonly < n <= count and other <= count-n, "header")
    keys = [f.read(32) for _ in range(count)]
    _need(len(set(keys)) == count, "repeated_key")
    for key, sig in zip(keys, sigs):
        Ed25519PublicKey.from_public_bytes(key).verify(sig, message)
    f.read(32)
    ops = []
    for _ in range(f.count()):
        p, a, b = f.byte(), list(f.vector()), f.vector()
        _need(n <= p < count and all(j < count for j in a), "account_index")
        ops.append((p, a, b))
    _need(f.offset == len(data), "trailing_data")
    return keys, ops, n, sha256(data).hexdigest()


def _leaf(e, b, user):
    gross = _amount(e["gross_usdc"])
    depth = int.from_bytes(b[24:28], "little")
    _need(len(b) == 28+32*depth and depth <= 24 and
          b[:8] == sha256(b"global:claim").digest()[:8] and
          b[8:16] == gross.to_bytes(8, "little") and
          int.from_bytes(b[16:24], "little") in (0, gross), "full_claim")
    node = keccak(b"\x00"+keccak(_key(e["escrow"])+user+b[8:16]))
    for pos in range(28, len(b), 32):
        node = keccak(b"".join(sorted((node, b[pos:pos+32]))))
    _need(node.hex() == e["payout_root"], "award_proof")
    return gross


def _tokens(rows, keys):
    _need(type(rows) is list and len(rows) in (1, 2, 3), "token_accounts")
    by_index = {}
    for row in rows:
        i, a = _u(row["accountIndex"]), row["uiTokenAmount"]
        _need(i < len(keys) and i not in by_index and row["mint"] == MINT and
              row["programId"] == TOKEN and _u(a["decimals"]) == 6, "token_context")
        by_index[i] = (keys.index(_key(row["owner"])), _amount(a["amount"]))
    return by_index


def _execution(result, keys):
    m = result["meta"]
    _need(m["err"] is None and m["status"] == {"Ok": None} and
          m["loadedAddresses"] == {"readonly": [], "writable": []}, "execution")
    _need(all(type(m[k]) is list and len(m[k]) == len(keys)
              for k in ("preBalances", "postBalances")), "native_accounts")
    before, after = [[_u(n) for n in m[k]] for k in ("preBalances", "postBalances")]
    _need(sum(before)-sum(after) == _u(m["fee"]) > 0, "native_fee")
    return m, before, after, _tokens(m["preTokenBalances"], keys), _tokens(m["postTokenBalances"], keys)

def _claim(e, keys, ops, n):
    (pos, (p, a, data)), = [(i, op) for i, op in enumerate(ops) if keys[op[0]] == _key(PROGRAM)]
    _need(len(a) == 14 and len(set(a)) == 13 and a[0] == a[1] == n-2 and a[2] == n-1 and
          a[-1] == p and all(i >= n for i in a[3:]), "claim_accounts")
    _need(keys[a[0]] == _key(e["worker"]), "other_worker")
    _need([keys[i] for i in a[2:6]] == list(map(_key, (e["compliance"], e["escrow"], MINT,
                                                       e["vault"]))), "different_award")
    _need([keys[i] for i in a[8:13]] == [_key(TOKEN), _key(ATA), bytes(32),
                                           _key(CONFIG), _key(EVENT)], "program_accounts")
    gross = _leaf(e, data, keys[a[0]])
    others = []
    for i, (q, acc, b) in enumerate(ops):
        if pos == i:
            continue
        if keys[q] == _key(COMPUTE):
            _need(not acc and (b[:1], len(b)) in ((b"\x02", 5), (b"\x03", 9)), "compute")
        elif keys[q] == _key(AUX):
            _need(len(acc) == 1 and len(b) in (13, 17, 26, 27, 37, 52), "auxiliary")
        else:
            others.append((i, q, acc, b))
    if n == 2:
        _need(not others, "other_instruction")
        return pos, a, gross, 0, 0, None
    (i, q, x, u), (j, r, y, v) = others
    _need(i < pos < j and q == a[10] and x == [0, a[0]] and len(u) == 12 and
          u[:4] == bytes((2, 0, 0, 0)) and r == a[8] and len(y) == 4 and
          y[:2] == [a[6], a[4]] and y[3] == a[0] and y[2] not in a and y[2] >= n and
          len(v) == 10 and v[0] == 12 and v[9] == 6, "unsupported_topup")
    top, onward = int.from_bytes(u[4:], "little"), int.from_bytes(v[1:9], "little")
    _need(top > 0 and 0 < onward < gross, "topup_amounts")
    return pos, a, gross, top, onward, y[2]


def _inner(m, keys, a, pos, gross, new, before, after):
    user, esc, mint, vault, dst, receipt, token, ata, system = (a[0], *a[3:11])
    group, = m["innerInstructions"]
    ops = group["instructions"]
    _need(_u(group["index"]) == pos and type(ops) is list and
          len(ops) == (8 if new else 3), "claim_inner")

    def check(index, program, accounts, payload, height=2):
        op = ops[index]
        _need(_u(op["programIdIndex"]) == program and _u(op["stackHeight"]) == height and
              type(op["accounts"]) is list and [_u(i) for i in op["accounts"]] == accounts and
              _b58(op["data"]) == payload, "execution_trace")

    def creation(i, address, space, owner, height):
        _need(before[address] == 0 < after[address], "deposit")
        payload = bytes(4)+after[address].to_bytes(8, "little")+space.to_bytes(8, "little")+keys[owner]
        check(i, system, [user, address], payload, height)

    if new:
        check(0, ata, [user, dst, user, mint, system, token], b"\x00")
        check(1, token, [mint], b"\x15\x07\x00", 3)
        creation(2, dst, 165, token, 3)
        check(3, token, [dst], b"\x16", 3)
        check(4, token, [dst, mint], b"\x12"+keys[user], 3)
    creation(-3, receipt, 74, a[-1], 2)
    units = gross.to_bytes(8, "little")
    check(-2, token, [vault, mint, dst, esc], b"\x0c"+units+b"\x06")
    event = bytes.fromhex("e445a52e51cb9a1d")+sha256(b"event:Claimed").digest()[:8]
    check(-1, a[-1], [a[-2]], event+keys[esc]+keys[user]+units*3+b"\x01")


def _observation(e, blob):
    v = _parse(blob)
    _need(v.keys() == {"genesis", "commitment", "signature", "result"} and
          v["genesis"] == GENESIS and v["commitment"] == "finalized", "source_context")
    t = v["result"]
    _need(type(t) is dict, "transaction_unavailable")
    slot = _u(t["slot"])
    _need(e["from_slot"] <= slot <= e["through_slot"], "outside_window")
    signature = _b58(v["signature"], 64)
    keys, ops, n, wire = _decode(t, signature)
    pos, a, gross, top, onward, payer = _claim(e, keys, ops, n)
    user, esc, vault, dst, receipt = a[0], a[3], a[5], a[6], a[7]
    m, before, after, pre, post = _execution(t, keys)
    new = dst not in pre
    _need(set(post) == ({vault, dst} if payer is None else {vault, dst, payer}) and
          set(pre) == set(post)-({dst} if new else set()), "extra_tokens")
    _need(pre[vault][0] == post[vault][0] == esc and pre[vault][1]-post[vault][1] == gross and
          pre.get(dst, (user, 0))[0] == post[dst][0] == user and
          post[dst][1]-pre.get(dst, (user, 0))[1] == gross-onward, "token_delta")
    if payer is not None:
        _need(pre[payer][0] == post[payer][0] == 0 and
              post[payer][1]-pre[payer][1] == onward, "payer_delta")
    _inner(m, keys, a, pos, gross, new, before, after)
    adjusted = before[:]
    adjusted[0] -= m["fee"]+top
    adjusted[user] += top
    for account in ([receipt, dst] if new else [receipt]):
        adjusted[account] += after[account]
        adjusted[user] -= after[account]
    _need(adjusted == after, "native_delta")
    # Compare every scoped token account and native balance. Log prose, floating UI
    # amounts and compute diagnostics are outside the proof.
    balances = [before, after, sorted(pre.items()), sorted(post.items())]
    body = json.dumps(balances, separators=(",", ":")).encode()
    award = sha256(b"AG/full-claim/1\x00"+_key(PROGRAM)+keys[esc]+keys[user]).hexdigest()
    return dict(award=award, payout_root=e["payout_root"], slot=slot, block_time=_u(t["blockTime"]),
                instruction=pos, signature_sha256=sha256(signature).hexdigest(),
                wire_sha256=wire, balances_sha256=sha256(body).hexdigest(),
                gross_usdc=str(gross), retained_usdc=str(gross-onward), onward_usdc=str(onward),
                top_up_lamports=str(top), network_fee_lamports=str(m["fee"]),
                fee_paid_by_worker=(user == 0), change_lamports=str(after[user]-before[user]),
                deposits_lamports=str(after[receipt]+(after[dst] if new else 0)))


def _hold(why):
    return dict(state="hold", reason=why, new_observations=0, **NO)


def locate_reference(pin, view, *, now, max_age):
    """Classify one local reader snapshot. All outcomes hold for proof of payment.

    Caller supplies UTC seconds for both reads and a trusted clock and age limit.
    The signature list says nothing about execution. Never write the journal here.
    """
    def decision(reason, **extra):
        return dict(_hold(reason), authorizes_read=False, proves_execution=False, **extra)

    try:
        p = _parse(pin)
        _need(p.keys() == {"slot", "blockhash", "signature"}, "reference_keys")
        slot = _u(p["slot"])
        _need(slot and any(_key(p["blockhash"])) and any(_b58(p["signature"], 64)), "empty_reference")
        v = _parse(view)
        base = {"genesis", "slot", "commitment", "first_available", "range_at"}
        _need(v.keys() in (base, base | {"block_at", "block"}), "view_keys")
        _need(v["genesis"] == GENESIS and _u(v["slot"]) == slot and
              v["commitment"] == "finalized", "source_context")
        limit, seen, start = _u(max_age), _u(v["range_at"]), _u(v["first_available"])
        _need(0 < seen <= _u(now) and now - seen <= limit, "range_time")
        if "block" not in v:
            return decision("outside_reported_history" if start > slot else "no_block_read")
        at = _u(v["block_at"])
        _need(seen <= at <= now and now - at <= limit, "block_time")
        block = v["block"]
        if block is None:
            return decision("outside_reported_history" if start > slot else "block_not_returned")
        _need(start <= slot, "inconsistent_history")
        fields = {"blockhash", "previousBlockhash", "parentSlot", "blockTime", "blockHeight"}
        _need(type(block) is dict and block.keys() in (fields, fields | {"signatures"}), "block_shape")
        _need(block["blockhash"] == p["blockhash"] and _u(block["parentSlot"]) < slot and
              block["previousBlockhash"] != block["blockhash"], "block_context")
        _key(block["previousBlockhash"])
        for key in ("blockTime", "blockHeight"):
            if block[key] is not None:
                _u(block[key])
        if "signatures" not in block:
            return decision("header_only")
        entries = block["signatures"]
        _need(type(entries) is list and 0 < len(entries) <= 2500, "list_size")
        _need(all(any(_b58(s, 64)) for s in entries) and len(set(entries)) == len(entries),
              "ambiguous_list")
        if p["signature"] not in entries:
            return decision("absent_from_supplied_list", count=len(entries))
        return decision("listed_execution_unknown", count=len(entries), position=entries.index(p["signature"]))
    except _Stop as exc:
        return decision(str(exc))
    except (ValueError, TypeError, OverflowError, KeyError, IndexError, RecursionError):
        return decision("unsupported_evidence")


def compare(award, left, right, *, listing_signature=None):
    """Match one award against two base64 getTransaction results, wrapped in JSON.

    A missing or wrong public payout reference never requests another claim.
    A listed transaction must be tied to this exact award by the caller.
    """
    try:
        expected = _expected(award)
        a = _observation(expected, left)
        b = _observation(expected, right)
        _need(a == b, "views_disagree")
        if listing_signature is not None:
            _need(sha256(_b58(listing_signature, 64)).hexdigest() ==
                  a["signature_sha256"], "conflicting_listing")
        return dict(state="observed", listing="matched" if listing_signature is not None
                    else "not_supplied", facts=a, **NO)
    except _Stop as exc:
        return _hold(str(exc))
    except InvalidSignature:
        return _hold("invalid_signature")
    except (ValueError, TypeError, OverflowError, KeyError, IndexError, RecursionError):
        return _hold("unsupported_evidence")


def record(db, award, left, right, *, listing_signature=None):
    """Record an observation once in a caller-owned shared SQLite journal.

    Use one idle connection per worker. A new database has no other worker's history.
    A receipt first found by the worker can later gain listing evidence.
    """
    result = compare(award, left, right, listing_signature=listing_signature)
    if result["state"] != "observed":
        return result
    if not isinstance(db, sqlite3.Connection):
        return _hold("journal_required")
    f = result["facts"]
    content = json.dumps(f, sort_keys=True, separators=(",", ":"))
    award_id, receipt = f["award"], f["signature_sha256"]
    listed = int(listing_signature is not None)
    started = False
    try:
        if db.in_transaction:
            return _hold("busy_connection")
        db.execute("BEGIN IMMEDIATE")
        started = True
        db.execute("""CREATE TABLE IF NOT EXISTS ag_full_claim_v1(
            award TEXT NOT NULL PRIMARY KEY, receipt TEXT NOT NULL UNIQUE,
            facts TEXT NOT NULL, listed INTEGER NOT NULL CHECK(listed IN (0,1)))""")
        known = db.execute("SELECT award, receipt, facts, listed FROM ag_full_claim_v1 "
                           "WHERE award=? OR receipt=?", (award_id, receipt)).fetchall()
        if not known:
            db.execute("INSERT INTO ag_full_claim_v1 VALUES (?,?,?,?)",
                       (award_id, receipt, content, listed))
        else:
            _need(len(known) == 1 and tuple(known[0])[:3] == (award_id, receipt, content)
                  and known[0][3] in (0, 1), "journal_conflict")
            listed = max(listed, known[0][3])
            if listed != known[0][3]:
                db.execute("UPDATE ag_full_claim_v1 SET listed=1 WHERE award=?", (award_id,))
        db.execute("COMMIT")
        started = False
        return dict(result, new_observations=int(not known), ever_matched_listing=bool(listed))
    except _Stop as exc:
        return _hold(str(exc))
    except sqlite3.Error:
        return _hold("journal_unavailable")
    finally:
        if started:
            try:
                db.execute("ROLLBACK")
            except sqlite3.Error:
                pass
