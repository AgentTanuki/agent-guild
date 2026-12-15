// Offline verification of one pinned manifest, notary key and signed log note.
// No remote lookups, funds, package imports or proof of HTTP transport.
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createHash, createPublicKey, verify } from 'node:crypto'
import { isDeepStrictEqual } from 'node:util'

const pinned = {
  digest: "7797a22bb14fa0c1d171396599b620b3cba8617e4208edf98534b0b92410aca1",
  notary: "be1b4ee432dc9e21dcc367a6be4a5c0fb55cf1535663b5a5489dcd8cc56d4e22",
  log: "63eb5d1c79aecb71bee98c64297c21bf8f51dca0b936a340c3afa5b1c0776748",
  note: "756b5180cda9a0e3e00d75a47359828c572fabbc9b41d2268c60e506990137ee"
}
const sha = (...parts) => createHash('sha256').update(Buffer.concat(parts)).digest()
const hex = b => sha(b).toString('hex')
const b64 = s => Buffer.from(s,'base64')
const url64 = s => Buffer.from(s,'base64url')
const author = 'swarmmemo.com/log'
const eq = assert.deepEqual

function signed(key, data, signature, pin) {
  eq(key.length,32)
  eq(hex(key),pin)
  eq(signature.length,64)
  const publicKey = createPublicKey({key:{kty:'OKP', crv:'Ed25519', x:key.toString('base64url')},format:'jwk'})
  assert(verify(null, Buffer.from(data), publicKey, signature))
}

function inclusion(item, cp, index) {
  assert(isDeepStrictEqual(item.checkpoint,cp))
  eq(item.tree_size,cp.size)
  eq(item.leaf.index,index)
  let last = cp.size-1
  let node = sha(Buffer.of(0),Buffer.from(item.leaf.data))
  eq(node,b64(item.leaf.leaf_hash))
  for (const part of item.proof) {
    const other=b64(part)
    eq(other.length,32)
    assert(last>0)
    if ((index&1) || index===last) {
      node=sha(Buffer.of(1),other,node)
      while (index && !(index&1)) {index>>=1;last>>=1}
    } else {
      node=sha(Buffer.of(1),node,other)
    }
    index>>=1
    last>>=1
  }
  eq(last,0)
  eq(node,b64(cp.root))
  return JSON.parse(item.leaf.data)
}

function validate(raw, {receipt:r, proof:p}) {
  eq(hex(raw),pinned.digest)
  const cp=p.checkpoint
  eq(cp.origin,author)
  eq(cp.key_id,pinned.log)
  eq(cp.size,36019)
  eq(hex(Buffer.from(cp.note)),pinned.note)
  const body=author+'\n'+cp.size+'\n'+cp.root+'\n'
  const start=body+'\n— '+author+' '
  assert(cp.note.startsWith(start))
  const signature=b64(cp.note.slice(start.length).trim())
  eq(signature.subarray(0,4).toString('hex'),'97d01fe0')
  signed(url64(cp.public_key),body,signature.subarray(4),pinned.log)
  eq(p.related.length,1)
  const key=inclusion(p.related[0],cp,2183)
  eq(key.op,'notary.key')
  eq(key.key_id,pinned.notary)
  eq(key.public_key,r.public_key)
  const event=inclusion(p,cp,36012)
  eq(event,{v:1,kind:'notary',op:'notary.stamp',seq:5840,hash:pinned.digest,
            key_id:pinned.notary,signature:r.signature,at:1797345184})
  const fields={schema:'swarmmemo-notary/1',service_id:'swarmmemo.com',hash:event.hash,
                time:event.at,seq:event.seq,key_id:event.key_id}
  eq(JSON.parse(r.payload),fields)
  for (const [k,value] of Object.entries(fields)) eq(r[k],value)
  signed(url64(key.public_key),r.payload,url64(event.signature),pinned.notary)
  return {digest:r.hash,reported_stamp_utc:new Date(r.time*1000).toISOString(),
          seq:r.seq,checkpoint:cp.size,recorded:true,source_origin_proven:false,authorizes_payment:false}
}

const raw=readFileSync(new URL('observations.json',import.meta.url))
const details=JSON.parse(readFileSync(new URL('checkpoint.json',import.meta.url)))
const result=validate(raw,details)
assert.throws(()=>validate(Buffer.concat([raw,Buffer.of(10)]),details))
const changes=[
  d=>{d.receipt.hash='0'.repeat(64)},
  d=>{d.receipt.payload+=' '},
  d=>{d.receipt.signature=d.receipt.signature.slice(1)},
  d=>{d.proof.proof.reverse()},
  d=>{d.proof.related[0].leaf.index++},
  d=>{d.proof.checkpoint.public_key=d.receipt.public_key},
  d=>{d.proof.checkpoint.note+=' '},
  d=>{d.proof.leaf.data+=' '}
]
for (const change of changes) {
  const copy=structuredClone(details)
  change(copy)
  assert.throws(()=>validate(raw,copy))
}
console.log(JSON.stringify({...result,negative_controls:changes.length+1}))
