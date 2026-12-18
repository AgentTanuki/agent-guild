// Independent calculation for the pinned fictional fixture only. No I/O beyond that file.
import { readFileSync } from 'node:fs'
import { createHash } from 'node:crypto'
import assert from 'node:assert/strict'

const hash = bytes => createHash('sha256').update(bytes).digest()
const raw = readFileSync(new URL('timeout.json', import.meta.url))
assert.equal(hash(raw).toString('hex'), '718fbfb1b5df903df74253dbed2dad4cc7e3629cb62ba582c094d9e1bdd93d42')
const fixture = JSON.parse(raw)
assert.equal(fixture.fictional, true)
assert.equal(fixture.grant, false)
const { principal, key, terms } = fixture.fields_utf8
const issuer = '01'.repeat(32)
const ref = 'ord_' + '02'.repeat(16)
const binding = hash(Buffer.concat([
  Buffer.from('ag/order/1\0', 'ascii'),
  Buffer.from(issuer, 'hex'),
  Buffer.from(ref, 'ascii'),
  ...[principal, key, terms].map(x => hash(Buffer.from(x, 'utf8')))
])).toString('hex')
const pinned = { format: 'agent-guild/order-reference/1', issuer, order_reference: ref, binding }
assert.deepEqual(fixture.initial, pinned)
const challenge = '03'.repeat(16)
assert.deepEqual(fixture.status_read, {
  method: 'POST', path: '/order-status', body: { order_reference: ref, challenge }
})
const expectedStatus = {
  ...pinned, phase: 'authorization_recorded', revision: 2, challenge, result_sha256: null
}
assert.deepEqual(fixture.reply, expectedStatus)
const variations = [
  { order_reference: 'ord_' + '04'.repeat(16) }, { issuer: 'ff'.repeat(32) },
  { binding: '00'.repeat(32) }, { challenge: '05'.repeat(16) },
  { revision: true }, { phase: 'result_stored' }, { result_sha256: '99'.repeat(32) }
]
for (const mod of variations) {
  assert.throws(() => assert.deepEqual({ ...fixture.reply, ...mod }, expectedStatus), assert.AssertionError)
}
const review = {
  inclusion: 'absent_in_checked_range', order_entitlement: 'unknown',
  file_agreement: 'unknown', payment_hold: true, authorized_actions: []
}
assert.equal(fixture.local_observation.inclusion, review.inclusion)
assert.deepEqual(fixture.expected, review)
console.log(JSON.stringify({ binding, mutations_rejected: variations.length, review }))
