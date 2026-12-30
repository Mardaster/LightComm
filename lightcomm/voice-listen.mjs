// LightComm voice LISTENER — joins a voice channel and plays incoming audio
// in real time through the system player (ALSA aplay / paplay), with optional
// WAV recording.
//
// Usage:
//   node voice-listen.mjs <seedHex> <userId> <cookie> <channel_id> [--record out.wav] [--list-only]
//
// Flow: /ws auth -> voice_join (wasm) -> voice_ticket -> /sfu?token ->
//       RecvOnly opus track -> RTP -> opus decode -> PCM -> aplay.
// Ctrl+C (SIGINT) leaves the channel cleanly.
import fs from 'node:fs';
import { spawn } from 'node:child_process';
import { createRequire } from 'node:module';
const require = createRequire('/home/Projects/LightComm/lightcomm/package.json');
const WebSocket = require('ws');
const ndc = require('node-datachannel');
const { PeerConnection, RtcpReceivingSession } = ndc;
let Opus = null;
try { Opus = require('@discordjs/opus'); } catch {}

const [seedHex, userId, cookie, channelId, ...rest] = process.argv.slice(2);
const flags = {};
const pos = [];
for (let i = 0; i < rest.length; i++) {
  const a = rest[i];
  if (a.startsWith('--')) {
    const eq = a.indexOf('=');
    if (eq > -1) { flags[a.slice(2, eq)] = a.slice(eq + 1); }
    else if (rest[i + 1] !== undefined && !rest[i + 1].startsWith('--')) { flags[a.slice(2)] = rest[++i]; }
    else flags[a.slice(2)] = true;
  } else pos.push(a);
}
// Stable session id: the server binds the WS to a session and revokes
// unknown/rotating ones. One sid per client instance, reused across reconnects.
const STABLE_SID = process.env.LC_SID || flags.sid || [...crypto.getRandomValues(new Uint8Array(16))].map(b=>b.toString(16).padStart(2,'0')).join('');

const inst = new WebAssembly.Instance(new WebAssembly.Module(fs.readFileSync(new URL('./lc.wasm', import.meta.url))), {});
const w = inst.exports; const mem = w.memory;
const enc = new TextEncoder(); const dec = new TextDecoder();
function writeBytes(arr) { const a = w.lc_alloc(arr.length); new Uint8Array(mem.buffer, a, arr.length).set(arr); return [a, arr.length]; }
function readOut(p) { const n = w.lc_out_len(); return p && n !== 0 ? new Uint8Array(mem.buffer, p, n).slice() : new Uint8Array(0); }
const seed = Buffer.from(seedHex, 'hex');
{ const p = w.lc_alloc(seed.length); new Uint8Array(mem.buffer, p, seed.length).set(seed); w.lc_init(p); w.lc_free(p, seed.length); }
const uidBytes = enc.encode(userId);

let ws, sfu, pc;
let authed = false, ticket = null, joined = false;
const events = [];
const midToUser = new Map();   // SFU trackmap: mid -> user_id

async function wsAuth() {
  for (let attempt = 1; attempt <= 4; attempt++) {
    authed = false;
    await new Promise((res) => {
      connectMain();
      ws.on('open', res);
      ws.on('error', (e) => { console.error('[ws error]', e.message); res(); });
      ws.on('close', (c) => { console.error('[ws closed]', c); });
    });
    const dl = Date.now() + 8000;
    while (!authed && Date.now() < dl) await wait(50);
    if (authed) return;
    console.error(`[ws] auth not confirmed (attempt ${attempt})`);
    try { ws.close(); } catch {}
    await wait(2000 * attempt); // backoff: server may rate-limit rapid reconnects
  }
}

function connectMain() {
  const q = new URLSearchParams({ proto: '2', sid: STABLE_SID, plat: 'web', dev: 'Firefox on Linux', ver: 'web' });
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
      if (evt.type === 'auth_ok') authed = true;
      if (evt.type === 'voice_ticket' && evt.channel_id === channelId) ticket = evt;
      events.push(evt);
    }
  });
}
const wait = ms => new Promise(r => setTimeout(r, ms));

// ---------- audio output ----------
function makePlayer() {
  const usePulse = !!flags.pulse;
  const cmd = usePulse ? 'paplay' : 'aplay';
  const args = usePulse
    ? ['--raw', '--format=s16le', '--rate=48000', '--channels=2', '--latency-msec=50']
    : ['-q', '-f', 'S16_LE', '-r', '48000', '-c', '2', '-t', 'raw', '-'];
  const p = spawn(cmd, args, { stdio: ['pipe', 'ignore', 'inherit'] });
  p.on('error', e => console.error('[player]', cmd, 'failed:', e.message));
  return p;
}

// ---------- opus decoder ----------
const decoder = Opus ? new Opus.OpusEncoder(48000, 2) : null;

function rtpPayload(buf) {
  // minimal RTP parse: V=2, return opus payload
  if (buf.length < 12) return null;
  const b = buf;
  if ((b[0] >> 6) !== 2) return null;
  const cc = b[0] & 0x0f;
  const x = (b[0] >> 4) & 1;
  let off = 12 + cc * 4;
  if (x) {
    if (off + 4 > b.length) return null;
    const extLen = b.readUInt16BE(off + 2);
    off += 4 + extLen * 4;
  }
  if (off >= b.length) return null;
  return b.subarray(off);
}

function wavHeader(dataLen) {
  const h = Buffer.alloc(44);
  h.write('RIFF', 0); h.writeUInt32LE(36 + dataLen, 4); h.write('WAVE', 8);
  h.write('fmt ', 12); h.writeUInt32LE(16, 16); h.writeUInt16LE(1, 20);
  h.writeUInt16LE(2, 22); h.writeUInt32LE(48000, 24); h.writeUInt32LE(48000 * 4, 28);
  h.writeUInt16LE(4, 32); h.writeUInt16LE(16, 34); h.write('data', 36); h.writeUInt32LE(dataLen, 40);
  return h;
}

let recFd = null, recBytes = 0;
if (flags.record) {
  recFd = fs.openSync(String(flags.record), 'w');
  fs.writeSync(recFd, wavHeader(0)); // placeholder header, sizes patched on exit
}

function play(pcm) {
  if (!player) return;
  try { player.stdin.write(pcm); } catch {}
  if (recFd) { fs.writeSync(recFd, pcm); recBytes += pcm.length; }
}

let player = null;

// ---------- main ----------
await wsAuth();
if (!authed) { console.log(JSON.stringify({ ok: false, error: 'auth_timeout' })); process.exit(1); }

{ const [a, b] = writeBytes(enc.encode(channelId));
  const ptr = w.lc_pack_voice_join(a, b); w.lc_free(a, b); ws.send(readOut(ptr)); }

{ const dl = Date.now() + 8000; while (!ticket && Date.now() < dl) await wait(100); }
if (!ticket) { console.log(JSON.stringify({ ok: false, error: 'no_ticket', events })); process.exit(1); }
console.error(`[voice] joined ${channelId} (node ${ticket.node_id})`);

let iceUrls = [];
try { iceUrls = JSON.parse(process.env.LC_ICE || '[]'); } catch {}

pc = new ndc.PeerConnection('lc-listen', { iceServers: iceUrls.length ? iceUrls : ['stun:stun.l.google.com:19302'] });
pc.onStateChange(s => console.error('[pc]', s));
pc.onLocalCandidate((cand, mid) => {
  try { const c = JSON.parse(cand); if (c.candidate) sfu.send(JSON.stringify({ type: 'candidate', candidate: c.candidate })); } catch {}
});
pc.onTrack(track => {
  console.error('[track] mid=', track.mid(), 'type=', track.type());
  try { track.setMediaHandler(new RtcpReceivingSession()); } catch (e) { console.error('[track] handler fail:', e.message); }
  track.onMessage(msg => {
    msgCount++;
    const buf = Buffer.isBuffer(msg) ? msg : (msg && msg.data !== undefined ? Buffer.from(msg.data) : null);
    if (msgCount <= 3 || msgCount % 100 === 0) console.error(`[msg #${msgCount}] len=${buf ? buf.length : 'null'}`);
    if (!buf || buf.length < 3) return;
    const payload = rtpPayload(buf);
    if (!payload || !payload.length) { if (msgCount <= 3) console.error('[msg] no rtp payload'); return; }
    if (!decoder) return;
    try {
      const pcm = decoder.decode(payload);
      if (pcm && pcm.length) play(pcm);
    } catch (e) { if (msgCount <= 3) console.error('[decode]', e.message); }
  });
});
let msgCount = 0;

sfu = new WebSocket('wss://chat.bvnet.org/sfu?token=' + encodeURIComponent(ticket.token), { headers: { Cookie: cookie, 'User-Agent': 'Mozilla/5.0' } });
sfu.on('open', () => {
  const audio = new ndc.Audio('audio', 'RecvOnly');
  audio.addOpusCodec(111);
  const track = pc.addTrack(audio);
  track.setMediaHandler(new RtcpReceivingSession());
  pc.setLocalDescription('offer');
  sfu.send(JSON.stringify({ type: 'offer', sdp: pc.localDescription().sdp }));
  track.onMessage(msg => {
    if (!(msg instanceof Buffer) && msg.data === undefined) return;
    const buf = Buffer.isBuffer(msg) ? msg : (msg.data ? Buffer.from(msg.data) : null);
    if (!buf || buf.length < 3) return;
    const payload = rtpPayload(buf);
    if (!payload || !payload.length) return;
    if (!decoder) return;
    try {
      const pcm = decoder.decode(payload);
      if (pcm && pcm.length) play(pcm);
    } catch {}
  });
});
sfu.on('message', (data) => {
  try {
    const m = JSON.parse(data.toString());
    if (m.type === 'answer' && m.sdp) {
      console.error('[sfu] answer sdp:', m.sdp.slice(0, 250));
      pc.setRemoteDescription(m.sdp, 'answer');
    }
    else if (m.type === 'offer' && m.sdp) {
      console.error('[sfu] server-offered renegotiation, answering');
      try {
        pc.setRemoteDescription(m.sdp, 'offer');
        // libdatachannel may auto-complete renegotiation (state stable) —
        // then the generated answer is already in localDescription().
        const st = pc.signalingState();
        let ld = pc.localDescription();
        console.error('[sfu] state after setRemote:', st, 'local type:', ld && ld.type);
        if (ld && ld.type === 'answer') {
          sfu.send(JSON.stringify({ type: 'answer', sdp: ld.sdp }));
          console.error('[sfu] auto-answer sent');
        } else if (st && st !== 'stable') {
          pc.setLocalDescription('answer');
          ld = pc.localDescription();
          if (ld && ld.sdp) sfu.send(JSON.stringify({ type: 'answer', sdp: ld.sdp }));
          console.error('[sfu] answer sent');
        } else {
          console.error('[sfu] stable without answer — cannot respond');
        }
      } catch (e) {
        console.error('[sfu] renegotiation fail:', e.message, 'state=', pc.signalingState());
      }
    }
    else if (m.type === 'candidate' && m.candidate) { try { pc.addRemoteCandidate(m.candidate, 'audio'); } catch {} }
    else if (m.type === 'trackmap' && Array.isArray(m.tracks)) {
      for (const t of m.tracks) if (Array.isArray(t) && t.length >= 2) {
        midToUser.set(String(t[0]), String(t[1]));
        console.error('[speakers]', [...midToUser.entries()].map(([mid,u]) => `${mid}=${u}`).join(' '));
      }
    } else if (m.type === 'speaking') {
      console.error(`[speaking] ${m.user_id} ${m.speaking ? 'START' : 'stop'}`);
    } else {
      console.error('[sfu other]', JSON.stringify(m).slice(0, 140));
    }
  } catch {}
});

player = makePlayer();
console.error('[ready] listening... Ctrl+C to stop');

// periodic stats
const statTimer = setInterval(() => {
  console.error(`[stats] received=${pc.bytesReceived()} speakers=${midToUser.size}`);
}, 10000);

function cleanup() {
  clearInterval(statTimer);
  try { const [a,b] = writeBytes(enc.encode(channelId)); const p = w.lc_pack_voice_leave(a,b); w.lc_free(a,b); ws.send(readOut(p)); } catch {}
  if (recFd) {
    try {
      const riffSize = Buffer.alloc(4); riffSize.writeUInt32LE(36 + recBytes, 0);
      fs.writeSync(recFd, riffSize, 0, 4, 4);
      const dataSize = Buffer.alloc(4); dataSize.writeUInt32LE(recBytes, 0);
      fs.writeSync(recFd, dataSize, 0, 4, 40);
      fs.closeSync(recFd);
      console.error(`[record] saved ${flags.record} (${recBytes} bytes PCM)`);
    } catch {}
  }
  try { player?.stdin?.end(); } catch {}
  try { pc?.close(); } catch {}
  try { sfu?.close(); } catch {}
  try { ws?.close(); } catch {}
  process.exit(0);
}
process.on('SIGINT', cleanup);
process.on('SIGTERM', cleanup);
// stay alive
setInterval(() => {}, 1 << 30);
