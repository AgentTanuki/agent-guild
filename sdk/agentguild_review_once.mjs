// Node 24, one POSIX host, one trusted private directory on a durable local disk.
// A committed row is permanent, including after a worker crash or a refusal.
import { DatabaseSync } from "node:sqlite";
import { openSync, closeSync, lstatSync, realpathSync } from "node:fs";
import { dirname, isAbsolute, resolve } from "node:path";
import { createHash, randomBytes } from "node:crypto";

function check(path, parent) {
  const s = lstatSync(path);
  if (!(parent ? s.isDirectory() : s.isFile() && s.nlink === 1)
      || !isAbsolute(path) || resolve(path) !== path || realpathSync(path) !== path
      || s.uid !== process.getuid() || (s.mode & 0o077) !== 0) {
    throw new Error("Use a private, canonical local journal path");
  }
}

function transact(path, execute) {
  check(dirname(path), true);
  check(path, false);
  const db = new DatabaseSync(path, { timeout: 2000, allowExtension: false });
  try {
    db.exec("PRAGMA trusted_schema=OFF; PRAGMA synchronous=EXTRA; PRAGMA fullfsync=ON;");
    const mode = db.prepare("PRAGMA journal_mode").get().journal_mode;
    if (mode !== "delete" || db.prepare("PRAGMA synchronous").get().synchronous !== 3) {
      throw new Error("Unexpected journal settings");
    }
    db.exec("BEGIN IMMEDIATE");
    const value = execute(db);
    db.exec("COMMIT");
    return value;
  } finally {
    db.close();
  }
}

// Call once at provisioning. Keep the ID independently. Never auto-create from a worker.
export function createReviewJournal(path) {
  check(dirname(path), true);
  closeSync(openSync(path, "wx", 0o600));
  const identity = randomBytes(32).toString("hex");
  return transact(path, db => {
    db.exec("CREATE TABLE journal (id TEXT PRIMARY KEY) STRICT;");
    db.exec("CREATE TABLE reviews (digest TEXT PRIMARY KEY) STRICT;");
    db.prepare("INSERT INTO journal VALUES (?)").run(identity);
    return identity;
  });
}

// Every attempt for the same purchase must reuse the same application order ID.
// The caller isolates this journal from untrusted input, backup restores or copies.
export function reviewReservation(path, identity) {
  if (typeof identity !== "string" || !/^[a-f0-9]{64}$/.test(identity)) {
    throw new TypeError("Missing independent journal ID");
  }
  return function reserveReview(orderId) {
    if (typeof orderId !== "string" || !/^[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,127}$/.test(orderId)) {
      return false;
    }
    const digest = createHash("sha256").update(orderId).digest("hex");
    return transact(path, db => {
      const ids = db.prepare("SELECT id FROM journal").all();
      if (ids.length !== 1 || ids[0].id !== identity) throw new Error("Wrong journal");
      const result = db.prepare("INSERT INTO reviews VALUES (?) ON CONFLICT(digest) DO NOTHING").run(digest);
      return result.changes === 1;
    });
  };
}
