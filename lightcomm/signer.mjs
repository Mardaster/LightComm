// Ed25519 signer for the LightComm identity key using the site's WASM.
// Usage: node signer.mjs <seedHex> <payload>
// Prints JSON: { pubkey_b64, sig_b64 }
import fs from 'node:fs';
import { createRequire } from 'node:module';
const require = createRequire(import.meta.url);

const [, , seedHex, payload] = process.argv;
if (!seedHex || payload === undefined) {
  console.error('usage: node signer.mjs <seedHex> <payload>');
  process.exit(1);
}

const wasmBytes = fs.readFileSync(new URL('./lc.wasm', import.meta.url));
const inst = new WebAssembly.Instance(new WebAssembly.Module(wasmBytes), {});
const w = inst.exports;
const mem = w.memory;

function writeBytes(arr) {
  const a = w.lc_alloc(arr.length);
  new Uint8Array(mem.buffer, a, arr.length).set(arr);
  return [a, arr.length];
}
function readOut(ptr) {
  const n = w.lc_out_len();
  return ptr && n !== 0 ? Buffer.from(new Uint8Array(mem.buffer, ptr, n).slice()) : Buffer.alloc(0);
}

const seed = Buffer.from(seedHex, 'hex');
const p = w.lc_alloc(seed.length);
new Uint8Array(mem.buffer, p, seed.length).set(seed);
w.lc_init(p);
w.lc_free(p, seed.length);

const pub = readOut(w.lc_pubkey());
const [pp, pl] = writeBytes(Buffer.from(payload, 'utf8'));
const sigPtr = w.lc_sign(pp, pl);
const sig = readOut(sigPtr);

console.log(JSON.stringify({
  pubkey_b64: pub.toString('base64'),
  sig_b64: sig.toString('base64'),
}));
