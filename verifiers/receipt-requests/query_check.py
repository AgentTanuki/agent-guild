"""Offline comparison only. Optional dependency httpx 0.29.0. No Client or send."""
from collections import Counter
from hashlib import sha256
from itertools import permutations
import json

from handover import components, load, request_pin


def compare():
    import httpx

    base = "https://seller.example/report?"
    fields = components(load()["requests"]["A"])

    def fingerprint(url):
        return request_pin(**{**fields, "target_uri": url.encode("ascii")}).hex()

    def measure(candidates, originals):
        pins = [fingerprint(s) for s in candidates]
        counts = Counter(pins)
        return dict(distinct=len(counts), same=sum(a == b for a, b in zip(originals, pins, strict=True)),
                    largest_group=max(counts.values()),
                    ordered_list_sha256=sha256("\n".join(pins).encode("ascii")).hexdigest())

    rows = list(permutations("a=1 a=2 b=1 b=2 c=1 c=2".split()))
    urls = [base + "&".join(row) for row in rows]
    originals = [fingerprint(url) for url in urls]
    views = {
        "direct": [str(httpx.Request("POST", url).url) for url in urls],
        "merge_empty": [str(httpx.URL(url).copy_merge_params({})) for url in urls],
        "replace_empty": [str(httpx.Request("POST", url, params={}).url) for url in urls],
        "by_name": [base + "&".join(sorted(row, key=lambda item: item.split("=")[0])) for row in rows],
        "by_pair": [base + "&".join(sorted(row)) for row in rows],
    }
    return dict(synthetic=True, httpx=httpx.__version__, inputs=len(set(originals)),
                results={name: measure(values, originals) for name, values in views.items()})


if __name__ == "__main__":
    print(json.dumps(compare(), indent=2))
