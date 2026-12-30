import fs from 'node:fs';
const [seedHex, payload] = process.argv.slice(2);
const inst = new WebAssembly.Instance(new WebAssembly.Module(fs.readFileSync(new URL('./lc.wasm', import.meta.url))), {});
const w = inst.exports; const mem = w.memory;
const enc = new TextEncoder();
function writeBytes(arr) { const a = w.lc_alloc(arr.length); new Uint8Array(mem.buffer, a, arr.length).set(arr); return [a, arr.length]; }
function readOut(p) { const n = w.lc_out_len(); return p && n !== 0 ? Buffer.from(new Uint8Array(mem.buffer, p, n).slice()) : Buffer.alloc(0); }
const seed = Buffer.from(seedHex, 'hex');
const p = w.lc_alloc(seed.length); new Uint8Array(mem.buffer, p, seed.length).set(seed); w.lc_init(p); w.lc_free(p, seed.length);

// sign twice — deterministic?
const s1 = readOut(w.lc_sign(...writeBytes(enc.encode(payload))));
const s2 = readOut(w.lc_sign(...writeBytes(enc.encode(payload))));
console.log('deterministic:', s1.equals(s2));

// verify pure-python sig with wasm
const pure = Buffer.from(process.argv[3], 'base64');
const pub = readOut(w.lc_pubkey());
const [pp, pl] = writeBytes(enc.encode(payload));
const [sp, sl] = writeBytes(pure);
const pureOk = w.lc_verify_ed25519(...[pub, pub.length ? 32 : 32].length ? [pp, pl, sp, sl] : [pp, pl, sp, sl]);
// call with correct arg order: (pubkey_ptr?, ...) unknown; use raw: pubkey, msg, sig
const pub2 = readOut(w.lc_pubkey());
const [a, b] = writeBytes(pub2);
const [c, d] = writeBytes(enc.encode(payload));
const [e, f] = writeBytes(pure);
let v1 = 'err';
try { v1 = w.lc_verify_ed25519(a, b, c, d, e, f) === 1; } catch (err) { v1 = 'throw ' + err.message; }
const nodeSig = Buffer.from(process.argv[4], 'base64');
const [g, h] = writeBytes(nodeSig);
let v2 = 'err';
try { v2 = w.lc_verify_ed25519(a, b, c, d, g, h) === 1; } catch (err) { v2 = 'throw ' + err.message; }
console.log('pure valid per wasm:', v1);
console.log('node valid per wasm:', v2);
