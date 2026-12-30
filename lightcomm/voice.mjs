// LightComm voice: WebRTC audio via SFU signaling (node-datachannel).
// Usage:
//   node voice.mjs <seedHex> <userId> <cookie> <channel_id> join [wait_ms]
//   node voice.mjs <seedHex> <userId> <cookie> <channel_id> leave
// Flow: WS /ws auth -> voice_join (wasm) -> voice_ticket -> WS /sfu?token ->
//       offer {type:'offer', sdp} -> answer -> audio.
import fs from 'node:fs';
import { createRequire } from 'node:module';
const require = createRequire('/home/Projects/LightComm/lightcomm/package.json');
const WebSocket = require('ws');
const ndc = require('node-datachannel');
const { PeerConnection } = ndc;

const [seedHex, userId, cookie, channelId, action = 'join', ...rest] = process.argv.slice(2);
const waitMs = Number(rest[0]) || 15000;

const inst = new WebAssembly.Instance(new WebAssembly.Module(fs.readFileSync(new URL('./lc.wasm', import.meta.url))), {});
const w = inst.exports; const mem = w.memory;
const enc = new TextEncoder(); const dec = new TextDecoder();
function writeBytes(arr) { const a = w.lc_alloc(arr.length); new Uint8Array(mem.buffer, a, arr.length).set(arr); return [a, arr.length]; }
function readOut(p) { const n = w.lc_out_len(); return p && n !== 0 ? new Uint8Array(mem.buffer, p, n).slice() : new Uint8Array(0); }
const seed = Buffer.from(seedHex, 'hex');
{ const p = w.lc_alloc(seed.length); new Uint8Array(mem.buffer, p, seed.length).set(seed); w.lc_init(p); w.lc_free(p, seed.length); }
const uidBytes = enc.encode(userId);

let ws, authed = false, ticket = null, pc = null, sfu = null;
const events = [];

function connectMain() {
  const sid = [...crypto.getRandomValues(new Uint8Array(16))].map(b=>b.toString(16).padStart(2,'0')).join('');
  const q = new URLSearchParams({ proto: '2', sid, plat: 'web', dev: 'Firefox · Linux', ver: 'web' });
  ws = new WebSocket('wss://chat.bvnet.org/ws?' + q, { headers: { Cookie: cookie, 'User-Agent': 'Mozilla/5.0' } });
  ws.binaryType = 'arraybuffer';
  ws.on('message', (data, isBinary) => {
    if (!isBinary) return;
    const [d, b] = writeBytes(new Uint8Array(data));
    const [e, c] = writeBytes(uidBytes);
    const out = readOut(w.lc_process_rx(d, b, e, c));
    w.lc_free(d, b); w.lc_free(e, c);
    if (out.length < 2) return;
    const tag = out[0];
    if (tag === 1) ws.send(out.subarray(1));
    else {
      const evt = JSON.parse(dec.decode(out.subarray(1)));
      events.push(evt);
      if (evt.type === 'auth_ok') authed = true;
      if (evt.type === 'voice_ticket' && evt.channel_id === channelId) ticket = evt;
    }
  });
}

const wait = ms => new Promise(r => setTimeout(r, ms));

await new Promise((res, rej) => { connectMain(); ws.on('open', res); ws.on('error', rej); });
const dl = Date.now() + 8000;
while (!authed && Date.now() < dl) await wait(50);
if (!authed) { console.log(JSON.stringify({ ok: false, error: 'auth_timeout', events })); process.exit(1); }

if (action === 'leave') {
  const [a, b] = writeBytes(enc.encode(channelId));
  const ptr = w.lc_pack_voice_leave(a, b); w.lc_free(a, b);
  ws.send(readOut(ptr));
  await wait(500);
  console.log(JSON.stringify({ ok: true, left: channelId }));
  process.exit(0);
}

// join
{ const [a, b] = writeBytes(enc.encode(channelId));
  const ptr = w.lc_pack_voice_join(a, b); w.lc_free(a, b); ws.send(readOut(ptr)); }

const dl2 = Date.now() + 8000;
while (!ticket && Date.now() < dl2) await wait(100);
if (!ticket) { console.log(JSON.stringify({ ok: false, error: 'no_ticket', events })); process.exit(1); }

// ICE servers from /api/ice are fetched by the Python client and passed via env.
let iceUrls = [];
try { iceUrls = JSON.parse(process.env.LC_ICE || '[]'); } catch {}
const iceConf = iceUrls.map(u => (typeof u === 'string' ? u : u.urls));

pc = new PeerConnection('lightcomm-voice', { iceServers: iceConf });
pc.onStateChange(s => console.error('[pc]', s));
pc.onGatheringStateChange(s => console.error('[ice]', s));
pc.onLocalCandidate((cand, mid) => {
  try { const c = JSON.parse(cand); if (c.candidate) sfu.send(JSON.stringify({ type: 'candidate', candidate: c.candidate })); } catch {}
});
pc.onTrack(t => console.error('[track]', t.mid(), t.type()));

// SFU websocket (same-origin)
const sfuUrl = 'wss://chat.bvnet.org/sfu?token=' + encodeURIComponent(ticket.token);
sfu = new WebSocket(sfuUrl, { headers: { Cookie: cookie, 'User-Agent': 'Mozilla/5.0' } });
sfu.on('open', () => {
  // receive-only audio media, then send offer
  const audio = new ndc.Audio('audio', 'RecvOnly');
  audio.addOpusCodec(111);
  pc.addTrack(audio);
  pc.setLocalDescription('offer');
  const ld = pc.localDescription();
  sfu.send(JSON.stringify({ type: 'offer', sdp: ld.sdp }));
  console.error('[sfu] offer sent');
});
sfu.on('message', (data) => {
  try {
    const msg = JSON.parse(data.toString());
    if (msg.type === 'answer' && msg.sdp) {
      pc.setRemoteDescription(msg.sdp, 'answer');
    } else if (msg.type === 'candidate' && msg.candidate) {
      pc.addRemoteCandidate(msg.candidate, 'audio');
    } else {
      console.error('[sfu]', JSON.stringify(msg).slice(0, 200));
    }
  } catch (e) { console.error('[sfu parse]', e.message); }
});
sfu.on('close', () => console.error('[sfu] closed'));
sfu.on('error', e => console.error('[sfu err]', e.message));

const end = Date.now() + waitMs;
let bytes0 = 0;
while (Date.now() < end) {
  await wait(500);
  const b = pc.bytesReceived();
  if (b > bytes0) bytes0 = b;
  if (b > 0) break;
}
// hold a bit to actually receive audio
await wait(Math.min(3000, Math.max(0, end - Date.now())));
console.log(JSON.stringify({
  ok: true,
  node_id: ticket.node_id,
  bytes_received: pc.bytesReceived(),
  ice_state: pc.iceState(),
  voice_events: events.filter(e => e.type === 'voice_state' || e.type === 'voice_snapshot'),
}));
try { pc.close(); } catch {}
try { sfu.close(); } catch {}
try { ws.close(); } catch {}
process.exit(0);
