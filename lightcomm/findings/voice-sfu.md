# LightComm voice/SFU — полный протокол (отправка аудио, контроль SFU, P2P)

Источник: декомпилированный фронтенд `/tmp/opencode/lightcomm/app.js` + живые проверки
(voice-listen.mjs и проба SendRecv против `wss://chat.bvnet.org/sfu`, 2026-12-30).
SFU на стороне сервера — **str0m 0.6.3** (Rust WebRTC, `o=str0m-0.6.3` в answer).

---

## 1. Общий флоу входа в голос

```
WS /ws (auth, lc.wasm-обфускация)
  -> client: voice_join {channel_id}            (wasm lc_pack_voice_join)
  <- server: voice_ticket {channel_id, sfu_url, node_id, token}
GET /api/ice  (cookie) -> ice_servers + ttl
WSS {sfu_url}/sfu?token=<token>
  -> client: offer {sdp}       (первым, сразу после open)
  <- server: answer {sdp}
  <-> candidate {candidate}    (trickle, обе стороны)
  <-> ping/pong                (клиент шлёт ping каждые 2500 мс)
  <- trackmap / speaking / watchtarget / offer (renegotiation)
```

Выход: `voice_leave {channel_id}` через main WS (+ закрыть SFU WS и PC).

### voice_ticket — поля (проверено живой сессией)

```json
{"type":"voice_ticket",
 "channel_id":"main_tetst_1797938151605",
 "sfu_url":"same-origin",
 "node_id":"node-198",
 "token":"eyJjaGFubmVsX2lkIj...EoZ3lRzSh6k9C1MtnDQfRTzmPZy2zZ5krre-uPzzswk"}
```

- `token` = base64url(JSON payload) + `.` + HMAC-подпись. Payload:
  `{"channel_id":"...","user_id":"u-...","exp_ms":1798639865463}`.
  **Время жизни ~80–90 секунд** от выдачи — билет одноразовый/краткоживущий;
  переподключение к SFU требует нового `voice_join`.
- `sfu_url`: `"same-origin"` → `wss://<host><base>/sfu?token=...`; иначе
  `${sfu_url.replace(/\/+$/,"")}/sfu?token=${encodeURIComponent(token)}`
  (альтернативный нода/регион). `node_id` — просто отображение в UI.
- WS /sfu открывается с той же cookie (`lc_app_gate=...`), других параметров
  URL кроме `token` нет.

### /api/ice

```json
{"ttl":900,"ice_servers":[
 {"urls":["stun:turn.bvnet.org:3478"]},
 {"urls":["turn:turn.bvnet.org:3478?transport=udp",
          "turn:turn.bvnet.org:3478?transport=tcp",
          "turns:turn.bvnet.org:5349?transport=tcp"],
  "username":"1798640522:u-<masked>",
  "credential":"SPCwHJDEzCbbhtw4mbGs9JxDiQQ="}]}
```

TURN-креды **временные** (формат `expiry_unix:uid`, окно 900 с, ttl совпадает).
Клиент маппит 1:1 в `RTCPeerConnection({iceServers})` — `urls`/`username`/`credential`.
Нужно запрашивать /api/ice перед каждым соединением и передавать серверы целиком
(наш `client.py._ice_servers()` теряет username/credential — надо чинить).

---

## 2. Signaling SFU: таблица сообщений

Направление C→S (JSON по WS /sfu):

| type | поля | когда |
|---|---|---|
| `offer` | `sdp` | сразу после open; повторно при добавлении/снятии трека (renegotiation, `lj()`) |
| `candidate` | `candidate` (строка `a=candidate:...` **без** sdpMid/sdpMLineIndex) | на каждый локальный ICE-candidate |
| `ping` | — | каждые 2500 мс (RTT = время до `pong`) |
| `watchscreen` | `user_id` \| `null` | подписка на чужую трансляцию экрана (null = отписка) |
| `answer` | `sdp` | только в ответ на серверный `offer` (renegotiation) |

S→C:

| type | поля | значение |
|---|---|---|
| `answer` | `sdp` | ответ на наш offer |
| `offer` | `sdp` | сервер инициирует renegotiation (напр. добавил чужой трек). Клиент: если state≠stable → `rollback`, затем setRemote(answer-цикл) и шлёт `answer` |
| `candidate` | `candidate` | ICE сервера |
| `trackmap` | `tracks: [[mid, user_id], ...]` | мапа mid→владелец; по ней аудитория/громкость |
| `speaking` | `user_id`, `speaking: bool` | детект речи (VAD на сервере) |
| `watchtarget` | `user_id\|null`, `mids: [..]` | подтверждение/смена цели watchscreen |
| `pong` | — | ответ на ping |

Сообщений `mute`, `peerjoined`, `peerleft` на SFU-WS **нет** — состав участников
приходит через main WS (`voice_snapshot`, `voice_state`), mute тоже через main WS.

---

## 3. Отправка микрофона (что делает браузер)

Веб-клиент всегда создаёт PC с **двунаправленным** аудио:

1. `getUserMedia({audio:{echoCancellation, noiseSuppression, autoGainControl,
   channelCount:1, deviceId:{ideal:inputDeviceId}}})`.
2. Опционально пропускает поток через AudioWorklet-денойзер (RNNoise, 48 кГц)
   + GainNode (micGain) → новый MediaStream.
3. `pc.addTrack(track, stream)` — обычный transceiver, `direction=sendrecv`.
4. Mute — **не** сообщение SFU: `track.enabled=false` локально + `voice_state_set`
   в main WS. Track при mute остаётся в SDP.
5. Offer шлёт клиент (`createOffer` → `{type:'offer',sdp}`), SFU отвечает answer.

SDP нашего offer (node-datachannel, SendRecv) — сервер принял без правок:

```
m=audio 34400 UDP/TLS/RTP/SAVPF 111
a=mid:audio
a=sendrecv
a=rtcp-mux
a=rtpmap:111 opus/48000/2
a=fmtp:111 minptime=10;maxaveragebitrate=96000;stereo=1;sprop-stereo=1;useinbandfec=1
a=setup:actpass
```

Answer SFU (str0m):

```
m=audio 9 UDP/TLS/RTP/SAVPF 111
a=mid:audio
a=sendrecv
a=rtpmap:111 opus/48000/2
a=rtcp-fb:111 transport-cc
a=fmtp:111 minptime=10;useinbandfec=1
a=ssrc:2910600389 cname:...      <- сервер тоже шлёт медиа (это его downlink к нам)
a=setup:passive
```

Ключевое: **одна m-line `audio`, sendrecv с обеих сторон**. Отправка = просто
слать RTP/opus в тот же SSRC, что и приёмный путь (в libdatachannel — track
с `SendRecv`/`SendOnly`); отдельного «uplink» транссивера нет.
Параметры opus, которые принимает SFU: `minptime=10`, `useinbandfec=1`,
`stereo=1`, до `maxaveragebitrate=96000`. Браузерные ограничения не задают битрейт
через SDP-munging — только стандартный fmtp; источник 48 кГц mono/stereo.

VAD/«speaking» считается на сервере (или клиент шлёт своё — браузер показывает
и своё локальное `speaking` из локального анализатора громкости, но в SFU это
не сигнализируется; сервер рассылает `speaking` всем).

---

## 4. Main WS: voice-состояния

| тип | payload (после wasm-распаковки) | упаковка |
|---|---|---|
| `voice_join` | `{channel_id}` | `lc_pack_voice_join` |
| `voice_leave` | `{channel_id}` | `lc_pack_voice_leave` |
| `voice_state_set` | `{channel_id, muted, deafened, streaming}` | `lc_pack_voice_state(buf, len, muted?1:0, deafened?1:0, streaming?1:0)` |
| <- `voice_ticket` | см. выше | |
| <- `voice_snapshot` | `{rooms:[{channel_id, participants:[{user_id,muted,deafened,streaming}]}]}` | состояние всех голосовых |
| <- `voice_state` | `{channel_id, user_id, joined, muted, deafened, streaming}` | вход/выход/смена флагов участника |
| <- `voice_activity` | `{channel_id, activity}` | активность канала |

Мьют/деаф: клиент шлёт `voice_state_set` при каждом изменении
(`qj()`/`rj()`), также при старте/остановке стрима (`streaming=1/0`).
Деафен клиент делает локально (громкость 0), на сервер шлёт только флаг.

## 5. Screen share / watchtarget

- `getDisplayMedia({video:{frameRate:60}, audio:true})` → `pc.addTrack(videoTrack)`
  → **renegotiation**: `createOffer` → `{type:'offer',sdp}` в SFU.
- Параллельно `voice_state_set {streaming:1}` (и `streaming:0` при остановке).
- Просмотр чужого стрима: `{type:'watchscreen', user_id}` → сервер отвечает
  `watchtarget {user_id, mids:[...]}` и включает downlink видео в trackmap.
- `set_activity` (main WS, `lc_pack_activity(room_id, code)`) — «печатаю/пишет
  голосовое» и т.п. (codes: none 0, typing 1, sending_photo 2, sending_file 3,
  recording_voice 4, recording_video 5) — к SFU отношения не имеет.

---

## 6. P2P-файлообмен (datachannel, не SFU)

Сигналинг — через main WS `p2p_signal` (wasm-обёртка над chat-фреймом),
kind'ы:

| kind | поля | смысл |
|---|---|---|
| `p2p_ping` / `p2p_pong` | `to` | presence/RTT пиров |
| `p2p_have_req` | `req_id`, `file_id`, `room_id?` | «у кого есть этот файл?» (запрос после релиза из облака) |
| `p2p_have_res` | `req_id`, `to`, `file_id`, `room_id?` | «у меня есть» |
| `p2p_offer` | `to`, `req_id`, `file_id`, `sdp`, `sdp_type` | офферер создаёт `RTCPeerConnection` + `createDataChannel('lc-media',{ordered:true})` |
| `p2p_answer` | `to`, `req_id`, `sdp`, `sdp_type` | ответ принимающего |
| `p2p_ice` | `to`, `req_id`, `candidate` (JSON-строка) | trickle ICE |
| `p2p_ws_req` | `to`, `req_id`, `file_id` | просьба переслать файл через WS-релей (fallback) |
| `p2p_ws_chunk` | `to`, `req_id`, `file_id`, `seq`, `total`, `data`(b64) | релей по WS, чанки ≤16 КБ, ≤256 штук (≤3 МБ) |

Протокол передачи (datachannel `lc-media`, binary):
- чанки по **16384 байт**, backpressure: ждать пока `bufferedAmount<524288`;
- конец — текстовое сообщение `"__EOF__"`;
- проверка `size` и `sha256`; несовпадение → fail;
- таймаут соединения 10 с; если ICE не поднялся за 2.2 с и файл ≤3 МБ —
  fallback на `p2p_ws_req`/`p2p_ws_chunk` через сервер;
- только для файлов ≤3 МБ в целом (условие `size<=3145728`).

---

## 7. Что добавить в voice-listen.mjs для отправки микрофона

1. **ICE**: брать `/api/ice` свежим запросом и передавать серверы **с**
   `username`/`credential` (сейчас `LC_ICE` приходит уже обрезанным).
2. **Track**: создать отправку. В node-datachannel:

   ```js
   const audio = new ndc.Audio('audio', 'SendRecv'); // или 'SendOnly'
   audio.addOpusCodec(111);
   const track = pc.addTrack(audio);
   ```

   (остальная сессия не меняется — m-line одна, sendrecv уже проверен сервером).
3. **Opus-энкодер** (@discordjs/opus уже есть): 48 кГц, mono, frame 960 сэмплов
   (20 мс), битрейт ≤96000 (реально 24000–32000 для голоса, fmtp позволяет
   до 96k), `fec=true`, `dtx` — опционально (сервер fmtp dtx не упоминает —
   лучше без DTX, чтобы не рвать-speaking).
4. **RTP-пакетинг**: SSRC произвольный (libdatachannel сам вставит свой в RTP),
   PT=111, timestamp 48000 Гц, marker на первом пакете, seq от случайного.
   Отправка: `track.sendMessageData?` — нет, для медиа в libdatachannel track
   в режиме SendRecv после согласования шлёт `track.sendRtp(buf)` / media
   handler'ом; проверенный вариант — оставить `RtcpReceivingSession` только на
   приём, а для отправки использовать `track.send(...)` (или вторую PeerConnection
   с SendOnly, если API текущей версии не позволяет микс).
5. **Mute**: `track.setEnabled(false)` (или остановить кодирование) +
   `voice_state_set {channel_id, muted, deafened:false, streaming:false}`
   через main WS (wasm `lc_pack_voice_state`).
6. **Renegotiation** при добавлении трека после коннекта: `createOffer` →
   `{type:'offer',sdp}`; в ответ либо `answer` SFU, либо серверный `offer`
   (тогда rollback-цикл как в браузере). У нас уже есть обработчик серверного offer.
7. **Ping**: каждые 2500 мс `{type:'ping'}` (для RTT и keepalive).
8. **Пере-join**: токен живёт ~85 с, но соединение живёт пока жив WS; при
   реконнекте к SFU обязательно новый `voice_join` → новый `voice_ticket`.

Пример SDP-offer'а отправителя — см. §3 (он уже валиден, SFU принял).

---

## 8. Пробелы нашего клиента

1. **Нет отправки вообще** — только RecvOnly track (заглушка-приёмник).
2. `client.py._ice_servers()` **теряет username/credential** TURN → через NAT
   под libdatachannel relay может не подняться.
3. Нет `ping` каждые 2.5 с (сессия держится, но RTT/keepalive отсутствуют).
4. Нет `voice_state_set` (наши участники показываются без флагов, mute не виден).
5. Нет обработки `watchtarget`/`watchscreen`, `voice_snapshot`, `voice_activity`.
6. Нет renegotiation-инициации (нужна для screen share; для аудио track задан
   сразу, так что не критично).
7. P2P-слой (`p2p_signal`, datachannel `lc-media`) отсутствует — нет приёма
   файлов, выкачанных из облака; после 24 ч/24-часовых protected-фото без
   P2P контент недоступен.
8. Токен билета краткоживущий (~85 с) — при реконнекте ждать `voice_ticket`
   заново (наш код это уже делает, но при ручном повторном заходе в SFU
   нельзя переиспользовать старый token).
