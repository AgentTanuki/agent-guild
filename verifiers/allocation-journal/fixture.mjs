// For an independent wire-format check against one fixed synthetic vector.
// Only this pinned vector. No input, journal, payment, or arbitrary key import.
import { strict as assert } from 'node:assert';
import { createHash, createPublicKey, verify } from 'node:crypto';
import { readFileSync } from 'node:fs';

const sha = value => createHash('sha256').update(value).digest('hex');
const file = readFileSync(new URL('fixture.json', import.meta.url));
assert.equal(sha(file), 'cbb6d71e614425b90db7b403db85d4e872b7032f74ccba3628edb3da10d18036');
const { protocol, synthetic, terms, packets, order, expected } = JSON.parse(file);
assert.equal(synthetic, true);
assert.equal(protocol, 'agent-guild/allocation-journal/v1');
const wire = value => JSON.stringify(value, (_, item) =>
  item && typeof item === 'object' && !Array.isArray(item)
    ? Object.fromEntries(Object.keys(item).sort().map(k => [k, item[k]]))
    : item);
const digest = (kind, value) => sha(wire({ protocol, kind, value }));
const policy = digest('agreed-scope', terms);
const slot = digest('payment-event', terms.event);
const seen = new Set();
const reasons = [];
for (const index of order) {
  const { statement, signature } = packets[index];
  const { signer, claim } = statement;
  assert.equal(statement.protocol, protocol);
  assert.equal(statement.kind, 'attest-full-allocation');
  assert.ok([terms.payer, terms.custodian].includes(signer));
  assert.equal(claim.slot, slot);
  assert.equal(claim.policy, policy);
  assert.equal(claim.allocation.length, terms.jobs.length);
  let total = 0n;
  claim.allocation.forEach(({ job, units }, i) => {
    assert.equal(job, terms.jobs[i].job);
    assert.ok(BigInt(units) >= 0n && BigInt(units) <= BigInt(terms.jobs[i].cap));
    total += BigInt(units);
  });
  assert.equal(total, BigInt(terms.total));
  const key = createPublicKey({ key: {
    kty: 'OKP', crv: 'Ed25519', x: Buffer.from(signer, 'hex').toString('base64url')
  }, format: 'jwk' });
  const check = text => verify(null, Buffer.from(text, 'ascii'), key, Buffer.from(signature, 'hex'));
  assert.ok(check(wire(statement)));
  assert.ok(!check(wire(statement) + ' '));
  const wasEmpty = !seen.size;
  seen.add(digest('complete-allocation', claim));
  reasons.push(seen.size > 1 ? 'conflict' : wasEmpty ? 'first_observation' : 'repeat_observation');
}
assert.deepEqual(reasons, expected);
assert.equal(seen.size, 2);
console.log(JSON.stringify({ fixture_only: true, reasons, slot, allocations: [...seen],
  decision: 'hold', authorized_actions: [], credit_units: null }));
