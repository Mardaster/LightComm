// LightComm realtime (WebSocket /ws) client — uses the site's lc.wasm for
// frame obfuscation/auth, exactly like the official web worker.
//
// Usage (one-shot modes, JSON on stdout):
//   node realtime.mjs <seedHex> <userId> <cookie> send    <room_id> <epoch> <text>
//   node realtime.mjs <seedHex> <userId> <cookie> edit    <room_id> <epoch> <seq> <text>
//   node realtime.mjs <seedHex> <userId> <cookie> delete  <room_id> <seq>
//   node realtime.mjs <seedHex> <userId> <cookie> fetch   <room_id> [after_seq] [limit] [wait_ms]
//   node realtime.mjs <seedHex> <userId> <cookie> listen  [wait_ms]
//
// The connection authenticates with the lc_app_gate session cookie (passed explicitly).

import fs from 'node:fs';
import { createRequire } from 'node:module';
const require = createRequire('/home/Projects/LLMTools/LLMWebControl/package.json');
const WebSocket = require('ws');

const [seedHex, userId, cookie, mode, ...args] = process.argv.slice(2);
if (!seedHex || !userId || cookie === undefined || !mode) {
  console.error('usage: realtime.mjs <seedHex> <userId> <cookie> <mode> ...');
  process.exit(1);
}

const WASM = new URL('./lc.wasm', import.meta.url);
const inst = new WebAssembly.Instance(new WebAssembly.Module(fs.readFileSync(WASM)), {});
const w = inst.exports;
const mem = w.memory;
const enc = new TextEncoder();
const dec = new TextDecoder();

function writeBytes(arr) {
  const a = w.lc_alloc(arr.length);
  new Uint8Array(mem.buffer, a, arr.length).set(arr);
  return [a, arr.length];
}
function readOut(ptr) {
  const n = w.lc_out_len();
  return ptr && n !== 0 ? new Uint8Array(mem.buffer, ptr, n).slice() : new Uint8Array(0);
}

const seed = Buffer.from(seedHex, 'hex');
const p = w.lc_alloc(seed.length);
new Uint8Array(mem.buffer, p, seed.length).set(seed);
w.lc_init(p);
w.lc_free(p, seed.length);

const uidBytes = enc.encode(userId);
const PING = Buffer.from([129, 164, 80, 105, 110, 103, 129, 165, 116, 115, 95, 109, 115, 0]);

function wsUrl() {
  const sid = process.env.LC_SID || [...crypto.getRandomValues(new Uint8Array(16))]
    .map(b => b.toString(16).padStart(2, '0')).join('');
  const q = new URLSearchParams({ proto: '2', sid, plat: 'web', dev: 'Firefox · Linux', ver: 'web' });
  return 'wss://chat.bvnet.org/ws?' + q.toString();
}

const events = [];
let authed = false;
let authInfo = null;
let ws = null;

function processBinary(data) {
  const [d, b] = writeBytes(new Uint8Array(data));
  const [e, c] = writeBytes(uidBytes);
  const outPtr = w.lc_process_rx(d, b, e, c);
  w.lc_free(d, b);
  w.lc_free(e, c);
  const out = readOut(outPtr);
  if (out.length < 2) return;
  const tag = out[0];
  const rest = out.subarray(1);
  if (tag === 1) {
    ws.send(rest); // handshake/response the protocol wants us to echo
  } else if (tag === 2) {
    const evt = JSON.parse(dec.decode(rest));
    if (evt.type === 'auth_ok') {
      authed = true;
      authInfo = evt;
    }
    events.push(evt);
    if (mode === 'listen') console.log(JSON.stringify(evt));
  }
}

function connect() {
  return new Promise((resolve, reject) => {
    ws = new WebSocket(wsUrl(), {
      headers: { Cookie: cookie, 'User-Agent': 'Mozilla/5.0' },
      maxPayload: 16 * 1024 * 1024,
    });
    ws.binaryType = 'arraybuffer';
    const fail = (err) => { try { ws.close(); } catch {} reject(err); };
    ws.on('open', () => resolve());
    ws.on('error', fail);
    ws.on('message', (data, isBinary) => {
      if (!isBinary) return; // p2p_signal text frames ignored
      processBinary(data);
    });
  });
}

function sendJSON(obj) {
  ws.send(Buffer.from(JSON.stringify(obj), 'utf8'));
}

function packChat(roomId, text, epoch, clientMsgId) {
  const nonce = Buffer.from(crypto.getRandomValues(new Uint8Array(12)));
  const [a, b] = writeBytes(enc.encode(clientMsgId));
  const [c, d] = writeBytes(enc.encode(roomId));
  const [e, f] = writeBytes(enc.encode(text));
  const [g] = writeBytes(nonce);
  const ptr = w.lc_pack_chat(a, b, c, d, Number(epoch) || 1, e, f, g);
  w.lc_free(a, b); w.lc_free(c, d); w.lc_free(e, f);
  return readOut(ptr);
}

function packEdit(roomId, seq, epoch, text) {
  const nonce = Buffer.from(crypto.getRandomValues(new Uint8Array(12)));
  const [a, b] = writeBytes(enc.encode(roomId));
  const [c, d] = writeBytes(enc.encode(text));
  const [e] = writeBytes(nonce);
  const ptr = w.lc_pack_edit(a, b, BigInt(seq), Number(epoch) || 1, c, d, e);
  w.lc_free(a, b); w.lc_free(c, d);
  return readOut(ptr);
}

function packDelete(roomId, seq) {
  const [a, b] = writeBytes(enc.encode(roomId));
  const ptr = w.lc_pack_delete(a, b, BigInt(seq));
  w.lc_free(a, b);
  return readOut(ptr);
}

function packSync(roomId, afterSeq, limit) {
  const [a, b] = writeBytes(enc.encode(roomId));
  const ptr = w.lc_pack_sync(a, b, BigInt(afterSeq || 0), Number(limit) || 100);
  w.lc_free(a, b);
  return readOut(ptr);
}

function randomMsgId() {
  return [...crypto.getRandomValues(new Uint8Array(16))]
    .map(b => b.toString(16).padStart(2, '0')).join('');
}

const wait = ms => new Promise(r => setTimeout(r, ms));

await connect();
// wait for auth_ok
const deadline = Date.now() + 8000;
while (!authed && Date.now() < deadline) await wait(50);
if (!authed) {
  console.error(JSON.stringify({ ok: false, error: 'auth_timeout', events }));
  process.exit(1);
}

if (mode === 'send') {
  const [roomId, epoch, ...rest] = args;
  const text = rest.join(' ');
  const frame = packChat(roomId, text, epoch, randomMsgId());
  ws.send(frame);
  // wait for our ack (or error)
  const end = Date.now() + 7000;
  while (Date.now() < end) {
    await wait(100);
    const ack = events.find(e => e.type === 'ack' || e.type === 'error');
    if (ack) {
      console.log(JSON.stringify({ ok: ack.type === 'ack', event: ack }));
      break;
    }
  }
} else if (mode === 'edit') {
  const [roomId, epoch, seq, ...rest] = args;
  ws.send(packEdit(roomId, seq, epoch, rest.join(' ')));
  await wait(1500);
  console.log(JSON.stringify({ ok: true, events: events.filter(e => ['ack', 'error', 'edited'].includes(e.type)) }));
} else if (mode === 'delete') {
  const [roomId, seq] = args;
  ws.send(packDelete(roomId, seq));
  await wait(1500);
  console.log(JSON.stringify({ ok: true, events: events.filter(e => ['ack', 'error', 'deleted'].includes(e.type)) }));
} else if (mode === 'fetch') {
  const [roomId, afterSeq = '0', limit = '100', waitMs = '4000'] = args;
  ws.send(packSync(roomId, afterSeq, limit));
  const end = Date.now() + Number(waitMs);
  while (Date.now() < end) {
    await wait(100);
    if (events.some(e => e.type === 'sync_res')) break;
  }
  const msgs = [];
  for (const e of events) {
    if (e.type === 'sync_res' && e.items) msgs.push(...e.items);
    else if (e.type === 'sync_res') msgs.push(e);
  }
  console.log(JSON.stringify({ ok: true, room_id: roomId, messages: msgs, raw_events: events }));
} else if (mode === 'voice') {
  // voice <channel_id> <action> [wait_ms]
  const [channelId, action, waitMsRaw] = args;
  const waitMs = Number(waitMsRaw) || 8000;
  function packVoice(op) {
    const [a, b] = writeBytes(enc.encode(channelId));
    let ptr;
    if (op === 'join') ptr = w.lc_pack_voice_join(a, b);
    else if (op === 'leave') ptr = w.lc_pack_voice_leave(a, b);
    else ptr = w.lc_pack_voice_state(a, b, 0, 0, 0);
    w.lc_free(a, b);
    return readOut(ptr);
  }
  if (action === 'join') ws.send(packVoice('join'));
  else if (action === 'leave') ws.send(packVoice('leave'));
  const end = Date.now() + waitMs;
  while (Date.now() < end) {
    await wait(100);
    const ticket = events.find(e => e.type === 'voice_ticket');
    if (ticket && action === 'join') {
      console.log(JSON.stringify({ ok: true, ticket }));
      break;
    }
  }
  if (action === 'leave') console.log(JSON.stringify({ ok: true, left: channelId }));
} else if (mode === 'listen') {
  const waitMs = Number(args[0]) || 10000;
  const end = Date.now() + waitMs;
  while (Date.now() < end) await wait(100);
}

try { ws.close(); } catch {}
process.exit(0);
