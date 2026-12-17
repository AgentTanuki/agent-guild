// SPDX-License-Identifier: Apache-2.0
// Compare *observations*. Never a substitute for verifying signed bytes.
// No network, storage, caller authority or payment handling.
import { createHash } from "node:crypto";
import { TextDecoder } from "node:util";

const MAX = 1_048_576;
const KEYS = "drop-keys/v1";
const PATHS = "drop-paths/v1";
const sha = bytes => createHash("sha256").update(bytes).digest("hex");
export class Refusal extends Error {}
function check(ok, reason) {
  if (!ok) throw new Refusal(reason);
}
function scalar(s) {
  check(typeof s === "string" && !/[\uD800-\uDFFF]/u.test(s), "invalid Unicode");
  return s;
}

export function policy(recipe, names) {
  check(recipe === KEYS || recipe === PATHS, "unknown recipe");
  check(Array.isArray(names) && names.length <= 64, "list");
  const unique = new Set();
  for (const token of names) {
    check(typeof token === "string" && token.length > 0 && token.length <= 1024, "entry");
    scalar(token);
    if (recipe === PATHS) {
      // This profile only removes members, never the entire document.
      check(token.startsWith("/") && !/~(?![01])/.test(token), "member pointer");
    }
    unique.add(token);
  }
  return { recipe, list: [...unique].sort() };
}

function textOf(input) {
  if (typeof input === "string") {
    check(input.length <= MAX && Buffer.byteLength(input) <= MAX, "input too large");
    return scalar(input);
  }
  check(input instanceof Uint8Array && input.byteLength <= MAX, "UTF-8 bytes");
  try {
    // Preserve a leading BOM so that the grammar rejects it.
    return new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(input);
  } catch {
    throw new Refusal("invalid UTF-8");
  }
}

// Parse every branch, including excluded branches, before projecting.
// Maps retain decoded keys without exposing prototype or property-order rules.
// Primitive tokens become complete JSON fragments. Never parse a number as JS Number.
function parse(text) {
  let at = 0, count = 0;
  const primitive = /(?:true|false|null|-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[Ee][+-]?[0-9]+)?)/y;
  function space() {
    while (at < text.length && /[\x20\t\n\r]/.test(text[at])) at++;
  }
  function quoted() {
    const start = at;
    check(text[at++] === '"', "string");
    while (at < text.length) {
      const c = text[at++];
      if (c === "\\") at++;
      if (c === '"') {
        let value;
        try { value = JSON.parse(text.slice(start, at)); }
        catch { throw new Refusal("string escape"); }
        return scalar(value);
      }
    }
    throw new Refusal("unclosed string");
  }
  function read(depth) {
    check(++count <= 65536 && depth <= 64, "structure limit");
    space();
    const c = text[at];
    if (c === '"') return JSON.stringify(quoted());
    const isObject = c === "{";
    if (!isObject && c !== "[") {
      primitive.lastIndex = at;
      const part = primitive.exec(text);
      check(part, "JSON value");
      at = primitive.lastIndex;
      return part[0];
    }
    at++;
    const close = isObject ? "}" : "]";
    const value = isObject ? new Map() : [];
    space();
    if (text[at] !== close) {
      for (;;) {
        if (isObject) {
          space();
          const key = quoted();
          check(!value.has(key), "duplicate key");
          space();
          check(text[at++] === ":", "missing colon");
          value.set(key, read(depth + 1));
        } else {
          value.push(read(depth + 1));
        }
        space();
        if (text[at] === close) break;
        check(text[at++] === ",", "missing comma");
      }
    }
    at++;
    return value;
  }
  const value = read(0);
  space();
  check(at === text.length, "trailing input");
  return value;
}

function exclude(root, pointer) {
  // Split before unescaping. Decode ~01 only once, as the literal token ~1.
  const parts = pointer.slice(1).split("/").map(s => s.replace(/~1/g, "/").replace(/~0/g, "~"));
  const leaf = parts.pop();
  let branch = root;
  for (const part of parts) {
    if (branch instanceof Map) branch = branch.get(part);
    else if (Array.isArray(branch)) {
      check(/^(?:0|[1-9][0-9]*)$/.test(part), "array index");
      branch = Object.hasOwn(branch, part) ? branch[part] : undefined;
    } else return; // Absent member.
  }
  check(!Array.isArray(branch), "array element removal unsupported");
  if (branch instanceof Map) branch.delete(leaf);
}

function emit(value, keys) {
  if (typeof value === "string") return value;
  if (Array.isArray(value)) return "[" + value.map(item => emit(item, keys)).join(",") + "]";
  const fields = [];
  for (const key of [...value.keys()].sort()) {
    if (!keys.has(key)) fields.push(JSON.stringify(key) + ":" + emit(value.get(key), keys));
  }
  return "{" + fields.join(",") + "}";
}

export function observation(input, recipe, list) {
  const spec = policy(recipe, list);
  const text = textOf(input);
  const tree = parse(text);
  const keys = new Set(recipe === KEYS ? spec.list : []);
  if (recipe === PATHS) for (const pointer of spec.list) exclude(tree, pointer);
  const canonical = emit(tree, keys);
  return {
    ...spec, raw_sha256: sha(text), semantic_sha256: sha(canonical),
    bytes: Buffer.byteLength(canonical)
  };
}

export function compare(left, right) {
  const a = observation(left.input, left.recipe, left.list);
  const b = observation(right.input, right.recipe, right.list);
  const comparable = a.recipe === b.recipe && JSON.stringify(a.list) === JSON.stringify(b.list);
  const state = !comparable ? "not_comparable" :
    a.semantic_sha256 === b.semantic_sha256 ? "same_projection" : "different_projection";
  return { left: a, right: b, same_bytes: a.raw_sha256 === b.raw_sha256, state,
    authorizes_payment: false, authorizes_retry: false, proves_delivery: false };
}
