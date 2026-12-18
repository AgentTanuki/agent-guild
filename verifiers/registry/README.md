# Find a pinned MCP release

A caller with an independently trusted release already knows the server's full name. Use one exact registry GET. A name search can miss that same release or return several publishers. The [three routes](routes.json) describe the payment recovery, payment safety and general servers for version 2.20.0. Each `release_file` path is relative to the repository root. The route map is a convenience for existing clients. Establish trust in your release separately.

## One server, one read

From the repository root, inspect the plan first.

```sh
pin=registry/x402-payment-recovery/server.json
check=verifiers/registry/registry_lookup.py
python3 -IB "$check" "$pin" --plan
```

A caller allowed to consult the public registry can fetch that URL with a separate HTTP client. Use the response body of a fresh HTTPS 200. Reject redirects, stale data and oversized bodies. This example requests metadata only.

```sh
curl --fail --silent --show-error --max-time 12 --max-filesize 2097152 \
  'https://registry.modelcontextprotocol.io/v0.1/servers/io.github.AgentTanuki%2Fx402-payment-recovery/versions/latest' \
  | python3 -IB "$check" "$pin"
```

The checker requires an active latest record and compares the entire decoded `server` object with the local release, including the publisher name, version, transport, endpoint and metadata. A later release produces a hold until you independently update the pin. A stale local capture can still match its old pin. The checker cannot establish origin, freshness, who controls a host, tool behavior, availability, price or spending authority. It never makes a request or returns permission to call a tool. Use your own connection and spending policy.

## Optional search audit

Use only public search terms. The generated queries appear in URLs. Keep credentials, task contents, customer data and payment information out of them. This step can measure a discovery problem after a release.

```sh
python3 -IB "$check" "$pin" --plan --phrase "payment recovery"
```

The plan preserves the literal search and adds a second query with runs of spaces replaced by one hyphen. It skips a redundant second request. Supply the exact response on standard input and the first page from each planned search in its own file.

```sh
python3 -IB "$check" "$pin" --phrase "payment recovery" \
  --literal literal.json --hyphenated hyphenated.json < exact.json
```

Each page covers at most 100 latest records. The audit reports the target on each page and the union of distinct names. `incomplete` flags a continuation cursor. A miss describes only the pages supplied. A conflict about the target or duplicate names within a page cause a hold. Other publishers cannot satisfy a match and their metadata is never copied into the result.

## Contract

* Python 3.10 or later. Run `python3 -IB verifiers/registry/test_lookup.py` for offline tests.
* Accept a trusted local JSON file for a single HTTPS Streamable HTTP remote, without packages, URL credentials, query or fragment. Use the default HTTPS port. Hold on unsupported shapes. Run schema and network validation separately.
* Each JSON input is limited to 2 MiB of UTF-8. Duplicate keys and non-integer numbers are unsupported. Search phrases use 3–64 ASCII letters, digits, spaces, periods, underscores or hyphens, starting and ending with a letter or digit.
* Exit 0 gives a plan or `metadata_match`. Exit 2 means hold. Treat any other error, missing answer or unexpected output as a hold. `call_authorized` stays false.

See the [official search and version behavior](https://github.com/modelcontextprotocol/registry/blob/main/docs/reference/api/official-registry-api.md) and the [five-directory field notes](../../docs/registry-fieldwork/README.md).
