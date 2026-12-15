"""Research helper for lost Base USDC receipts, with only an attempt time.

Pure window() maps an inclusive interval of Unix seconds to whole blocks.
locate() requires an explicit trusted read-only RPC function. It never contacts
AG. The selected provider sees the payer and nonce. No retries or payments.
See docs/RECOVERY_BY_TIME.md. Python 3.10+ with the adjacent recovery helper.
"""
if __package__:
    from . import agentguild_recovery as _original
else:
    import agentguild_recovery as _original

GENESIS_SECOND = 1_686_789_347
FIRST_FAST_HEIGHT = 53_556_127
FIRST_FAST_SECOND = 1_793_901_601
CHUNK = 100
MAX_HEIGHT = 2**64 - 1
_FIELDS = {"from_second", "through_second", "payer", "nonce", "payee", "amount_atomic"}


def _require(ok):
    if not ok:
        raise ValueError("inconsistent Base observation")


def _second(height):
    if height < FIRST_FAST_HEIGHT:
        return GENESIS_SECOND + height * 2
    return FIRST_FAST_SECOND + (height - FIRST_FAST_HEIGHT) // 5


def _left(second):
    lo, hi = 1, MAX_HEIGHT + 1
    while lo < hi:
        mid = (lo + hi) // 2
        if _second(mid) < second:
            lo = mid + 1
        else:
            hi = mid
    return lo


def window(from_second, through_second):
    """Return a (first, last) inclusive block pair, or None for a timestamp gap.

    Blocks start at 1. Whole seconds are inclusive, including all five blocks
    that can share a second. Reject oversized intervals without truncating them.
    """
    if not (type(from_second) is int and type(through_second) is int
            and _second(1) <= from_second <= through_second <= _second(MAX_HEIGHT)):
        raise ValueError("expected ordered whole Unix seconds on Base")
    start, end = _left(from_second), _left(through_second + 1) - 1
    if end < start:
        return None
    if end - start + 1 > _original.MAX_BLOCKS:
        raise ValueError("interval exceeds the recovery block limit")
    return start, end


class _Read:
    """Check boundaries before any private label reaches the RPC."""

    def __init__(self, rpc, start, end):
        self.raw, self.start, self.end = rpc, start, end
        self.blocks = {}
        self.log_reads = 0

    def chain(self):
        return _original._quantity(self.raw("eth_chainId", [])) == 8453

    def header(self, height=None):
        tag = "finalized" if height is None else hex(height)
        r = self.raw("eth_getBlockByNumber", [tag, False])
        n = _original._quantity(r["number"])
        _require(n <= MAX_HEIGHT and (height is None or n == height))
        h = _original._hash(r["hash"])
        parent = _original._hash(r["parentHash"])
        _require(_original._quantity(r["timestamp"]) == _second(n) and h != parent)
        old = self.blocks.setdefault(n, (h, parent))
        _require(old == (h, parent))
        if n - 1 in self.blocks:
            _require(self.blocks[n - 1][0] == parent)
        if n + 1 in self.blocks:
            _require(h == self.blocks[n + 1][1])
        return r

    def prepare(self):
        self.finalized = self.header()
        self.height = _original._quantity(self.finalized["number"])
        if self.end > self.height:
            return False
        for n in sorted({self.start - 1, self.start, self.end, self.end + 1}):
            if 0 < n <= self.height and n not in self.blocks:
                self.header(n)
        return True

    def logs(self, query):
        _require(query["address"] == _original.USDC and
                 query["fromBlock"] == hex(self.start) and query["toBlock"] == hex(self.end))
        events = []
        for lower in range(self.start, self.end + 1, CHUNK):
            upper = min(lower + CHUNK - 1, self.end)
            request = {**query, "fromBlock": hex(lower), "toBlock": hex(upper)}
            self.log_reads += 1
            response = self.raw("eth_getLogs", [request])
            _require(type(response) is list)
            for event in response:
                _require(lower <= _original._quantity(event["blockNumber"]) <= upper)
                events.append(event)
                if len(events) > 1:
                    # Enough evidence to reject. A single hit never ends a scan early.
                    return events
        return events

    def __call__(self, method, params):
        if method == "eth_chainId" and params == []:
            # Recheck after the boundary requests, before sending payer and nonce.
            return self.raw(method, params)
        if method == "eth_getBlockByNumber" and params == ["finalized", False]:
            return self.finalized
        if method == "eth_getLogs" and len(params) == 1 and not self.log_reads:
            return self.logs(params[0])
        if method == "eth_getTransactionReceipt" and len(params) == 1:
            _original._hash(params[0])
            return self.raw(method, params)
        if method == "eth_getBlockByNumber" and len(params) == 2 and params[1] is False:
            height = _original._quantity(params[0])
            _require(self.start <= height <= self.end)
            return self.header(height)
        raise ValueError("unexpected RPC request")


def locate(entry, *, rpc):
    """Locate one simple transfer by time with no transaction hash or height.

    Keep the original authorization's payer, nonce, receiver and amount
    independently. rpc(method, params) returns the JSON-RPC result or raises.
    Failed or incomplete observations never authorize another action.
    """
    if type(entry) is not dict or set(entry) != _FIELDS or not callable(rpc):
        raise ValueError("provide the six locator fields and trusted RPC")
    entry = entry.copy()
    bounds = window(entry["from_second"], entry["through_second"])
    start, end = bounds or (1, 1)
    terms = {k: entry[k] for k in ("payer", "nonce", "payee", "amount_atomic")}
    parsed = _original._locator_input(dict(**terms, from_block=start, to_block=end))
    if not bounds:
        return _original._result("unknown", reason="no_block_at_those_seconds")
    view = _Read(rpc, start, end)
    try:
        if not view.chain():
            return _original._result("unknown", reason="wrong_chain")
        if not view.prepare():
            return _original._result("unknown", reason="whole_window_not_finalized")
        result = _original._locate(view, *parsed)
        if result["status"] in ("matched_finalized_transfer", "cancellation_observed"):
            _require(view.log_reads == (end - start + CHUNK) // CHUNK)
            _require(entry["from_second"] <= _second(result["block_number"]) <= entry["through_second"])
        # Reject both a regressing finalized tip and a provider that has
        # changed the block at the original finalized height during the scan.
        _require(_original._quantity(view.header()["number"]) >= view.height)
        view.header(view.height)
        _require(view.chain())
    except Exception:
        return _original._result("unknown", reason="rpc_or_header_error")
    return {**result, "from_block": start, "to_block": end, "log_queries": view.log_reads}
