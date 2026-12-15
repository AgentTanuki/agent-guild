// Dispatch 8 only. Local files, no requests, no keys with signing authority.
import { createHash, createPublicKey, verify } from "node:crypto";
import { closeSync, constants, fstatSync, openSync, readFileSync, readSync } from "node:fs";
import { pathToFileURL } from "node:url";
import { isDeepStrictEqual } from "node:util";

const die = (ok, reason) => { if (!ok) throw new Error(reason); };
const sha = data => createHash("sha256").update(data).digest("hex");
const spec = readFileSync(new URL("pair.json", import.meta.url));
die(sha(spec) === "cb89c73f5538dde1be8a505901d820df86dd38b11b735a90716204651048ded4", "pair changed");
const pair = JSON.parse(spec);
const lines = pair.cases.map(c => [c.at, "GET", c.url, c.bytes, c.sha256].join(" ")).join("\n");
die(sha(lines) === pair.input_lines_sha256, "input lines changed");

const pubkey = hex => createPublicKey({
  key: Buffer.from("302a300506032b6570032100" + hex, "hex"), format: "der", type: "spki"
});
const device = pubkey(pair.device_ed25519_hex);
const hub = pubkey(pair.hub_ed25519_hex);

// The publisher's canonical form omits null object members. This is not JCS.
export function canon(v) {
  if (Array.isArray(v)) return "[" + v.map(canon).join(",") + "]";
  if (v === null || typeof v !== "object") return JSON.stringify(v);
  return "{" + Object.keys(v).filter(k => v[k] !== null).sort()
    .map(k => JSON.stringify(k) + ":" + canon(v[k])).join(",") + "}";
}

export function zeroAt(input, offset, before) {
  die(Buffer.isBuffer(input) && Number.isSafeInteger(offset) && offset >= 0 &&
      offset + 64 <= input.length && /^[0-9a-f]{64}$/.test(before) &&
      input.subarray(offset, offset + 64).equals(Buffer.from(before)), "field offset mismatch");
  const copy = Buffer.from(input);
  copy.fill(0x30, offset, offset + 64);
  return copy;
}

function edit(raw, c) {
  const altered = zeroAt(raw, c.byte_offset, c.before);
  die(sha(altered) === c.changed_sha256, "altered bytes differ");
  const original = JSON.parse(raw);
  if (c.role === "readings") original.candidates[0].payload_sha256 = "0".repeat(64);
  else original.statement.delivery.settlement_digest = "0".repeat(64);
  die(isDeepStrictEqual(original, JSON.parse(altered)), "wrong field changed");
  return altered;
}

// Deliberately compute every check. A bad digest can also break a signature.
// The raw files passed here are restricted to the pinned pair and its two local controls.
function inspect([rows, notice]) {
  const d = JSON.parse(rows), s = JSON.parse(notice);
  const { digest, ...settlement } = d.settlement;
  const computed = sha(canon(settlement));
  const msg = Buffer.from(canon(s.statement));
  const hashes = d.candidates.map(r => sha(Buffer.from(r.payload)) === r.payload_sha256);
  const sigs = d.candidates.map(r => verify(null, Buffer.from(r.payload), device,
                                            Buffer.from(r.signature_hex, "hex")));
  const checks = {
    payload_hash: hashes.length === 32 && hashes.every(Boolean),
    device_signature: sigs.length === 32 && sigs.every(Boolean),
    settlement_digest: computed === digest && computed === d.hashes.settlement_digest &&
      computed === s.statement.delivery.settlement_digest,
    statement_hash: sha(msg) === s.statement_canonical_sha256,
    hub_signature: verify(null, msg, hub, Buffer.from(s.hub_signature.signature_b64, "base64"))
  };
  return Object.keys(checks).filter(k => !checks[k]);
}

export function run(rows, notice) {
  const raw = [rows, notice];
  for (const [i, c] of pair.cases.entries()) {
    die(Buffer.isBuffer(raw[i]) && raw[i].length === c.bytes && sha(raw[i]) === c.sha256,
        "source differs, inconclusive");
  }
  const baseline = inspect(raw);
  die(baseline.length === 0, "originals failed");
  const controls = pair.cases.map((c, i) => {
    const changed = raw.slice();
    changed[i] = edit(raw[i], c);
    const failed = inspect(changed);
    die(isDeepStrictEqual(failed, c.failed_checks), "unexpected set of failed checks");
    return { pointer: c.pointer, changed_sha256: c.changed_sha256, failed };
  });
  return { input_lines_sha256: sha(lines), baseline_failed: baseline, controls };
}

function bounded(path, n) {
  const fd = openSync(path, constants.O_RDONLY | constants.O_NONBLOCK | constants.O_NOFOLLOW);
  try {
    const f = fstatSync(fd);
    die(f.isFile() && f.size === n, "source differs, inconclusive");
    const buf = Buffer.alloc(n);
    let pos = 0;
    while (pos < n) {
      const step = readSync(fd, buf, pos, n - pos, pos);
      die(step > 0, "short read");
      pos += step;
    }
    die(readSync(fd, Buffer.alloc(1), 0, 1, n) === 0, "trailing bytes");
    return buf;
  } finally {
    closeSync(fd);
  }
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) {
  try {
    die(process.argv.length === 4, "usage: node verify.mjs readings.json statement.json");
    const bytes = pair.cases.map((c, i) => bounded(process.argv[i + 2], c.bytes));
    console.log(JSON.stringify(run(...bytes)));
  } catch {
    console.error("Inconclusive. Check both paths, byte pins, runtime and signatures.");
    process.exitCode = 1;
  }
}
