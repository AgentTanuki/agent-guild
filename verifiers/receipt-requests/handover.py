"""Compare a replacement worker's request with the one pinned before handoff.

Uses only vectors.json, including its deliberately public test key. No network.
"""
from hashlib import sha256
import json
from pathlib import Path
import sys

from compare import CREATED, EXPIRES, VECTORS, check, load, require

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
from agentguild_request import Hold, check_request, request_pin  # noqa: E402


def components(request):
    require(type(request) is dict and set(request) == {
        "@method", "@target-uri", "accept", "accept-encoding", "content-type", "body"})
    require(all(type(value) is str for value in request.values()))
    return {key.lstrip("@").replace("-", "_"): value.encode("utf-8")
            for key, value in request.items()}


def sorted_pairs(request):
    # An intentionally lossy transformation. This is NOT URLSearchParams.sort().
    key = "@target-uri"
    path, query = request[key].split("?")
    return {**request, key: path + "?" + "&".join(sorted(query.split("&")))}


def examine(doc, retained, original_pin, *, clock):
    # Only the fixed historical answers are evaluated this way. The handoff
    # decision below separately enforces the reviewer's clock and prior pin.
    at_fixture = check(doc, "bound", retained, as_of=CREATED + 1)["result"]
    at_review = check(doc, "bound", retained, as_of=clock)["result"]
    try:
        check_request(original_pin, **components(retained))
        binding = "same"
    except (Hold, ValueError, TypeError):
        binding = "hold"
    if binding != "same":
        result = "hold_original"
    elif at_review == "request_matches":
        result = "matched_for_review"
    else:
        result = at_review
    return dict(at_fixture=at_fixture, at_review=at_review, local=binding, result=result,
                authorizes_payment=False, authorizes_replay=False,
                proves_delivery=False, proves_settlement=False)


def demo():
    require(sha256(VECTORS.read_bytes()).hexdigest() ==
            "99f5a912d466284cb8e67bd8515177ce4fe5f94c69bc1408d15d8ad84069049a")
    doc = load()
    a, b = (doc["requests"][key] for key in ("A", "B"))
    pa, pb = request_pin(**components(a)), request_pin(**components(b))
    require(pa != pb and a == sorted_pairs(b) and a["body"] == b["body"])
    return dict(
        synthetic=True,
        request_pins={"A": pa.hex(), "B": pb.hex()},
        cases={k: examine(doc, req, pin, clock=when) for k, req, pin, when in [
            ("as_sent_A", a, pa, CREATED + 1),
            ("as_sent_B", b, pb, CREATED + 1),
            ("B_pairs_sorted", sorted_pairs(b), pb, CREATED + 1),
            ("lost_pin", a, None, CREATED + 1),
            ("lost_request", None, pa, CREATED + 1),
            ("A_at_expiry", a, pa, EXPIRES),
        ]})


if __name__ == "__main__":
    if len(sys.argv) != 1:
        raise SystemExit("fixed transcript only")
    print(json.dumps(demo(), indent=2))
