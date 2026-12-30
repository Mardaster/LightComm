#!/usr/bin/env node
// Проверка seed: печать DH-публичного ключа, опционально сверка с целевым.
// Использование: node verify-seed.mjs <seedHex> [targetDhB64]
// Вывод: {dh: "<b64>", match: true|false|null}
import fs from 'node:fs';
const [seedHex, targetB64] = process.argv.slice(2);
const inst = new WebAssembly.Instance(new WebAssembly.Module(fs.readFileSync(new URL('./lc.wasm', import.meta.url))), {});
const w = inst.exports; const mem = w.memory;
const seed = Buffer.from(seedHex, 'hex');
const p = w.lc_alloc(seed.length); new Uint8Array(mem.buffer, p, seed.length).set(seed); w.lc_init(p); w.lc_free(p, seed.length);
const pkPtr = w.lc_dh_pubkey();          // сначала вызов, затем длина
const n = w.lc_out_len();
const pk = Buffer.from(new Uint8Array(mem.buffer, pkPtr, n).slice());
const out = { dh: pk.toString('base64'), match: targetB64 ? pk.toString('base64') === targetB64 : null };
process.stdout.write(JSON.stringify(out));
