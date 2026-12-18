"""Reproduce one price comparison or bound returning addresses from aggregate observations."""
import hashlib
import json
import sys
from decimal import Decimal, localcontext
from pathlib import Path
from statistics import median

PIN = "e18f0d5fa18d36e67698119fd01ee2bc9c5521a6792bed20ac1e6b5b2dd897e1"
COLUMNS = ["volume", "unique", "top1", "top3", "shared", "minimum", "median"]
SMALL = Decimal("0.01")
LARGE = Decimal("0.10")


def return_floor(unique, days):
    """Sharp minimum for the supplied counts and upper bound on distinct addresses."""
    if type(unique) is not int or not 0 <= unique <= 10**12:
        raise ValueError("supply an integer upper bound")
    if type(days) is not list or not 1 <= len(days) <= 366:
        raise ValueError("supply 1 to 366 dated slots")
    counts = [x for x in days if x is not None]
    if not counts or any(type(x) is not int or not 0 <= x <= unique for x in counts):
        raise ValueError("inconsistent daily counts")
    best = 0
    witness = None
    total = 0
    for k, n in enumerate(sorted(counts, reverse=True), 1):
        total += n
        if k < 2:
            continue
        # For any k dates, U addresses allow U + r*(k-1) appearances at most.
        bound = (total - unique + k - 2) // (k - 1)
        if bound > best:
            best = bound
            witness = dict(busiest_days=k, appearances=total, capacity_with_one_fewer=unique + (best-1)*(k-1))
    return dict(unique_ceiling=unique, observed_days=len(counts), missing_days=len(days)-len(counts),
                appearances=total, min_returning_addresses=best, witness=witness,
                requires_common_scope=True, identifies_a_customer=False)


def parse(raw):
    def single(pairs):
        if len(dict(pairs)) != len(pairs):
            raise ValueError("duplicate key")
        return dict(pairs)
    if not raw or len(raw) > 16384:
        raise ValueError("input size")
    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=single)
    if type(obj) is not dict or set(obj) != {"unique", "days"}:
        raise ValueError("expected unique and days")
    return return_floor(obj["unique"], obj["days"])


def dollars(amount):
    return format(amount.quantize(Decimal("0.01")), "f")


def volume(rows):
    return sum((r["volume"] for r in rows if r["volume"] is not None), Decimal(0))


def passes(row, strict=False):
    if not (row["volume"] and row["volume"] > 0 and row["unique"] is not None
            and row["unique"] >= (10 if strict else 5) and row["shared"] is False
            and row["top1"] is not None and row["top1"] < (Decimal(".25") if strict else Decimal(".50"))):
        return False
    return not strict or (row["top3"] is not None and row["top3"] < Decimal(".75"))


def summary(group):
    paired = [r for r in group if r["minimum"] is not None and r["median"] is not None]

    def score(field):
        values = [r[field] for r in paired]
        over = [r for r in paired if r[field] > LARGE]
        return dict(median=format(median(values), "f") if values else None,
                    at_most_one_cent=sum(v <= SMALL for v in values),
                    above_ten_cents=len(over), group_volume_usd=dollars(volume(over)))

    def cross(test):
        flags = [(test(r["minimum"]), test(r["median"])) for r in paired]
        return dict(both=flags.count((True, True)), minimum_only=flags.count((True, False)),
                    median_only=flags.count((False, True)), neither=flags.count((False, False)))

    volumes = sorted((r["volume"] for r in paired), reverse=True)
    return dict(screened=len(group), pairs=len(paired), omitted=len(group)-len(paired),
                minimum_missing=sum(r["minimum"] is None for r in group),
                median_missing=sum(r["median"] is None for r in group),
                screened_volume_usd=dollars(volume(group)), paired_volume_usd=dollars(volume(paired)),
                largest_service_volume_usd=dollars(volumes[0]) if volumes else None,
                without_largest_usd=dollars(volume(paired) - volumes[0]) if volumes else None,
                minimum=score("minimum"), settlement=score("median"),
                above_ten_cents=cross(lambda d: d > LARGE), at_most_one_cent=cross(lambda d: d <= SMALL))


def compare(raw):
    if hashlib.sha256(raw).hexdigest() != PIN:
        raise ValueError("check the snapshot version")
    snapshot = json.loads(raw)
    if snapshot["columns"] != COLUMNS:
        raise ValueError("unexpected columns")
    with localcontext() as ctx:
        ctx.prec = 50
        rows = []
        for item in snapshot["rows"]:
            row = dict(zip(COLUMNS, item, strict=True))
            for k in ("volume", "top1", "top3", "minimum", "median"):
                if row[k] is not None:
                    row[k] = Decimal(row[k])
            rows.append(row)
        positive = [r for r in rows if r["volume"] and r["volume"] > 0]
        cases = {}
        for case in snapshot["details"]:
            row = rows[case["row"]]
            info = dict(minimum=case_decimal(row["minimum"]), settlement=case_decimal(row["median"]),
                        strict=passes(row, True), excluded=case["exclude"])
            if not case["exclude"]:
                u, d = row["unique"], case["daily"]
                info["returns"] = return_floor(u, d)
                info["ten_percent_more"] = return_floor((11*u+9)//10, d)["min_returning_addresses"]
                info["drop_edge_dates"] = return_floor(u, d[1:-1])["min_returning_addresses"]
            cases[case["service"]] = info
        return dict(source=snapshot["source"], credit=snapshot["credit"], license=snapshot["license"],
                    changes=snapshot["changes"], as_of=snapshot["as_of"], sha256=PIN, listed=len(rows),
                    unmeasured=sum(r["volume"] is None for r in rows), positive=len(positive),
                    measured_volume_usd=dollars(volume(positive)),
                    base=summary([r for r in positive if passes(r)]),
                    strict=summary([r for r in positive if passes(r, True)]),
                    first=snapshot["first"], last=snapshot["last"], either_above_ten_cents=cases,
                    caveat="Service-level amounts. Neither individual endpoint prices nor independent buyers are established.")


def case_decimal(value):
    return format(value, "f") if value is not None else None


def main(args):
    try:
        if args == ["--floor"]:
            result = parse(sys.stdin.buffer.read(16385))
        elif not args:
            file = Path(__file__).resolve().with_name("snapshot.json")
            with file.open("rb") as src:
                result = compare(src.read(200001))
        else:
            raise ValueError("mode")
    except (OSError, ValueError, RecursionError, OverflowError):
        print('{"error":"check_mode_input_or_snapshot"}')
        return 1
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
