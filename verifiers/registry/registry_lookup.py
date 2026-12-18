"""Offline comparison of one pinned remote MCP release against public metadata.

Python 3.10+. No network, subprocess, installation, wallet, or server invocation.
Callers must supply an independently trusted pin and authentic registry responses.
"""
import argparse
import json
from pathlib import Path
import re
import sys
from urllib.parse import quote, urlsplit

API = "https://registry.modelcontextprotocol.io/v0.1/servers"
OFFICIAL = "io.modelcontextprotocol.registry/official"
LIMIT = 2 * 1024 * 1024
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]{0,126}/[A-Za-z0-9][A-Za-z0-9._-]{0,126}")
QUERY = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9 ._-]{1,62}[a-zA-Z0-9]")


def require(condition, message="invalid_input"):
    if not condition:
        raise ValueError(message)


def unique(pairs):
    obj = {}
    for key, value in pairs:
        require(key not in obj)
        obj[key] = value
    return obj


def unsupported_number(value):
    # Keep metadata comparisons exact. This small checker accepts integers only.
    raise ValueError("unsupported_number")


def decode(raw):
    require(type(raw) is bytes and 0 < len(raw) <= LIMIT)
    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=unique,
                     parse_constant=unsupported_number, parse_float=unsupported_number)
    require(type(obj) is dict)
    return obj


def stable(value):
    # Python's == alone would treat true, 1 as equivalent.
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def read_pin(raw):
    pin = decode(raw)
    name = pin.get("name")
    require(isinstance(name, str) and NAME.fullmatch(name), "invalid_pin")
    version = pin.get("version")
    require(isinstance(version, str) and version.strip(), "invalid_pin")
    remotes = pin.get("remotes")
    require(type(remotes) is list and len(remotes) == 1 and "packages" not in pin, "invalid_pin")
    remote = remotes[0]
    require(type(remote) is dict and remote.get("type") == "streamable-http", "invalid_pin")
    url = remote.get("url")
    require(isinstance(url, str) and url.isascii() and url.startswith("https://")
            and not re.search(r"[\x00-\x20\x7f@?#\\]", url), "invalid_pin")
    parts = urlsplit(url)
    require(parts.hostname and "%" not in parts.netloc and parts.port in (None, 443),
            "invalid_pin")
    stable(pin)
    return pin


def plan(raw_pin, phrase=None):
    """Return only registry GET URLs. With a full name one GET suffices."""
    name = read_pin(raw_pin)["name"]
    urls = {"exact": API + "/" + quote(name, safe="") + "/versions/latest"}
    if phrase is not None:
        require(type(phrase) is str and QUERY.fullmatch(phrase), "invalid_phrase")
        for key, text in (("literal", phrase), ("hyphenated", re.sub(" +", "-", phrase))):
            url = API + "?search=" + quote(text, safe="") + "&version=latest&limit=100"
            if url not in urls.values():
                urls[key] = url
    return urls


def compare(pin, row):
    require(type(row) is dict and set(row) == {"server", "_meta"}, "record_shape")
    require(stable(row["server"]) == stable(pin), "release_changed")
    meta = row["_meta"]
    require(type(meta) is dict, "record_shape")
    state = meta.get(OFFICIAL)
    require(type(state) is dict and state.get("status") == "active"
            and state.get("isLatest") is True, "inactive_or_superseded")


def page_stats(raw, pin):
    page = decode(raw)
    rows, info = page.get("servers"), page.get("metadata")
    require(type(rows) is list and len(rows) <= 100 and type(info) is dict, "page_shape")
    require(type(info.get("count")) is int and info["count"] == len(rows), "page_count")
    more = "nextCursor" in info
    if more:
        require(isinstance(info["nextCursor"], str) and info["nextCursor"].strip(), "cursor")
    names = set()
    for row in rows:
        require(type(row) is dict and type(row.get("server")) is dict, "record_shape")
        name = row["server"].get("name")
        require(isinstance(name, str) and name.strip() and name not in names, "ambiguous_page")
        names.add(name)
        if name == pin["name"]:
            compare(pin, row)
        else:
            require(name.casefold() != pin["name"].casefold(), "ambiguous_page")
    return names, {"on_page": pin["name"] in names, "names": len(names), "has_more": more}


def inspect(raw_pin, exact, phrase=None, pages=None):
    """A match covers the supplied metadata only. No endpoint is selected or called."""
    try:
        pin = read_pin(raw_pin)
        compare(pin, decode(exact))
        result = {"status": "metadata_match", "name": pin["name"], "version": pin["version"],
                  "call_authorized": False}
        if phrase is None:
            require(pages is None)
            return result
        expected = plan(raw_pin, phrase)
        require(type(pages) is dict and set(pages) == set(expected) - {"exact"}, "missing_page")
        seen, stats = set(), {}
        for key in pages:
            names, stats[key] = page_stats(pages[key], pin)
            seen.update(names)
        result["search"] = {"pages": stats, "unique_names_seen": len(seen),
                            "target_seen": pin["name"] in seen,
                            "incomplete": any(p["has_more"] for p in stats.values())}
        return result
    except (ValueError, OverflowError, RecursionError) as exc:
        return hold(exc)


def hold(exc):
    reasons = {"invalid_pin", "invalid_phrase", "record_shape", "release_changed",
               "inactive_or_superseded", "missing_page", "page_shape", "page_count",
               "cursor", "ambiguous_page", "unsupported_number"}
    code = str(exc) if type(exc) is ValueError and str(exc) in reasons else "invalid_input"
    return {"status": "hold", "reason": code, "call_authorized": False}


def bounded_read(path):
    with Path(path).open("rb") as f:
        return f.read(LIMIT + 1)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("pin", help="trusted local release server.json")
    cli.add_argument("--plan", action="store_true", help="emit GET URLs only")
    cli.add_argument("--phrase", help="optional public name search to audit")
    cli.add_argument("--literal", help="local JSON from literal first page")
    cli.add_argument("--hyphenated", help="local JSON from fallback first page")
    args = cli.parse_args()
    try:
        raw = bounded_read(args.pin)
        urls = plan(raw, args.phrase)
        paths = {k: v for k, v in vars(args).items() if k in ("literal", "hyphenated") and v}
        if args.plan:
            require(not paths)
            result = {"requests": urls, "call_authorized": False}
        else:
            require(set(paths) == set(urls) - {"exact"}, "missing_page")
            pages = {k: bounded_read(v) for k, v in paths.items()} or None
            result = inspect(raw, sys.stdin.buffer.read(LIMIT + 1), args.phrase, pages)
    except (ValueError, OverflowError, RecursionError, OSError) as exc:
        result = hold(exc)
    print(json.dumps(result, sort_keys=True))
    return 2 if result.get("status") == "hold" else 0


if __name__ == "__main__":
    raise SystemExit(main())
