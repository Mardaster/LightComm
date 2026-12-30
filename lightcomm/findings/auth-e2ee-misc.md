# LightComm API: исследования — auth/QR, E2EE, сервисные эндпоинты

Дата: 2026-12-30. Источники: декомпилированный фронтенд (`app.js`, `main.js` — auth-bundle, `worker.js` — WS-воркер), read-only curl-проверки на https://chat.bvnet.org.

---

## 1. Регистрация

### GET /api/registration/status
- Без параметров. Ответ: `{"open": true}` (поле `open`, bool).
- Фронтенд вызывает на экране логина/регистрации; `open=false` → «Регистрация временно закрыта администратором».

### POST /api/register
- **Без cookie** (выполняется до логина). Тело:

```json
{
  "user_id": "u-xxxxxxxxxxxx",          // клиент генерирует сам заранее!
  "pubkey_ed25519": "<base64 Ed25519 от seed>",
  "signature": "<base64 подпись payload 'register:<uid>:<nick>'>",
  "nick": "username",                   // a-z0-9_, 2..32, минимум 2 латинские буквы, lowercase
  "display_name": "Имя",                // до 48 символов, обязательно
  "bio": "строка или null",             // до 280, опционально
  "avatar_base64": "<data без data: prefix или null>" // 512x512 webp/png
}
```

- **Подпись**: payload `register:<user_id>:<nick>`, ts НЕ входит (в отличие от остальных эндпоинтов — тут в теле нет `timestamp_ms`!). Формат из app.js: `` `register:${C}:${y.nick}` `` → только `{pubkeyB64, sigB64}`.
- **Генерация ключа восстановления при регистрации**: НЕ на сервере. Клиент **создаёт seed локально** при первом запуске: `crypto.getRandomValues(new Uint8Array(32))` → сохраняет в IndexedDB (`lightcomm_v1` → store `keys` → запись `k="identity"`, поля `seed` (массив байт) и `userId`). userId генерируется как `u-` + hex первых 6 байт seed. Никакого пароля нет вообще — seed и есть аккаунт.
- Ответ: профиль пользователя (как после login).
- Валидация ника на клиенте (`Tc`): trim/lowercase, длина 2..32, `^[a-z0-9_]+$`, минимум 2 буквы `a-z`.

---

## 2. QR-логин (полный flow)

Две роли: **показывающий** (авторизованный, экспортирует ключ) и **сканирующий** (неавторизованный, получает seed). Два формата строки:

- `lcqr:1:<token>:<aesKeyB64Url>` — сканирующий сам забирает blob с сервера (claim).
- `lcqr:2:<token>:<aesKeyB64Url>` — сканирующий подтверждает на своей стороне (fulfill), затем опрашивает poll.

### Шифрование blob'а (общее для обоих)
- `aesKey` = 16 случайных байт (AES-128) → base64url (`+→-`, `/→_`, без `=`) — это и есть `aesKeyB64Url`, помещаемый **в QR-строку открыто** (ключ не передаётся на сервер!).
- `encrypted_blob` = base64( IV(12 байт) || AES-GCM(seed Plaintext = 32 байта identity-seed) ). IV всегда первые 12 байт blob'а.

### Flow lcqr:1 (ПК показывает, телефон сканирует и входит)
1. ПК: генерирует aesKey(16) + blob = AES-GCM(seed) → `POST /api/auth/qr/create` с телом:
   `{"user_id": uid, "timestamp_ms": ts, "signature": sig("qr_create:<uid>:<ts>"), "encrypted_blob": b64}`
   → ответ `{"token": "...", "expires_in": 90}`.
2. ПК рисует QR `lcqr:1:<token>:<aesKeyB64Url>`.
3. Телефон сканирует → `GET /api/auth/qr/claim/<token>` → ответ `{"encrypted_blob": b64}` (одноразово).
4. Телефон расшифровывает blob своим aesKey из QR → получает seed → дальше обычный `POST /api/login` с подписью `login:<ts>`.

### Flow lcqr:2 (телефон показывает, ПК на экране логина подтверждает)
1. ПК (неавторизованный) генерирует aesKey(16), показывают QR `lcqr:2:<token>?` — нет: сначала `POST /api/auth/qr/session/create` (**без тела**) → `{token, expires_in}`. QR = `lcqr:2:<token>:<aesKeyB64Url>`.
2. Телефон сканирует, расшифровывать пока нечего: он **шифрует свой seed** под этот aesKey: blob = AES-GCM(seed, aesKey из QR).
3. Телефон: `POST /api/auth/qr/session/fulfill` с телом:
   `{"token": t, "user_id": uid, "timestamp_ms": ts, "signature": sig("qr_fulfill:<uid>:<token>:<ts>"), "encrypted_blob": b64}`
4. ПК: каждые ~1.5 c `GET /api/auth/qr/session/poll/<token>` → пока `{ready:false}`; когда `{"ready": true, "encrypted_blob": b64}` → расшифровывает своим aesKey → seed → `POST /api/login`.

Т.е. seed между устройствами всегда ходит зашифрованным AES-GCM, aesKey передаётся только внутри QR-картинки; сервер видит лишь blob и токен.

Подписи: `qr_create:<uid>:<ts>`, `qr_fulfill:<uid>:<token>:<ts>`.

---

## 3. E2EE v2 (идентичности и ключи комнат)

Криптоядро — lc.wasm (X25519 + ChaCha20-Poly1305 + Ed25519). Все подписи — Ed25519 identity-ключа через wasm (`signPayload`).

### POST /api/e2ee/identity — публикация DH-ключа
Тело: `{"user_id": uid, "x25519_pub_b64": b64, "timestamp_ms": ts, "signature": sig}`
- payload: `e2ee_key:<uid>:<x25519_pub_b64>:<ts>`
- вызывается после логина, если `localStorage.lc_e2ee_id_pub_v2 != "<uid>:<x25519_b64>"` (кеш «опубликован»).
- Другой клиент, получив этот ключ, проверяет подпись локально: verify(pubkey_ed25519, `e2ee_key:<uid>:<x25519>:<ts>`, sig) и TOFU-хранит pubkey_ed25519 в `lc_e2ee_tofu_v2` (смена ключа = reject + warning).

### POST /api/e2ee/room/state — состояние ключей комнаты
Тело: `{"user_id": uid, "room_id": r, "timestamp_ms": ts, "signature": sig("e2ee_state:<uid>:<room>:<ts>")}`
Ответ:
```json
{
  "e2ee_enabled": true,          // если false — обычная комната, epoch=1, ключей нет
  "current_epoch": 2,
  "needs_rotation": false,
  "missing_member_ids": ["u-..."],  // участники без ключа текущей эпохи
  "epochs": [
    {"epoch": 2,
     "key_id_hex": "...16 байт hex",
     "created_by": "u-...",
     "created_at_ms": 123,
     "creator_pubkey_b64": "<Ed25519 создателя>",
     "creator_sig_b64": "<sig над 'e2ee_epoch:<room>:<epoch>:<key_id>:<created_by>:<created_at_ms>'>",
     "envelope_b64": "<93 байта: мой wrap ключа комнаты под мой DH>"}
  ],
  "members": [ {"user_id": "u-...", "pubkey_ed25519_b64": "...", "x25519_pub_b64": "...", "sig_b64": "...", "timestamp_ms": ...} ]
}
```
- `members` содержит DH-пабики участников **с подписями** (`e2ee_key:<uid>:<dh>:<ts>`), клиент верифицирует каждую перед использованием.
- Клиент разворачивает `envelope` своей эпохи функцией wasm `lc_unwrap_install_key(room_id, epoch, recipient_uid, envelope, key_id_hex, creator_pubkey, creator_sig, sig_msg)` — верифицирует подпись создателя и делает HKDF-unwrap под свой DH.

### POST /api/e2ee/room/publish — публикация НОВОЙ эпохи
Тело:
```json
{"user_id": uid, "room_id": r, "expected_epoch": <текущая с сервера>, "epoch": <новая = текущая+1>,
 "key_id_hex": "<hex 16 байт от нового ключа>",
 "envelopes": [ {"user_id": "u-...", "envelope_b64": "<93 байта>"}, ... ],
 "timestamp_ms": ts, "signature": sig("e2ee_epoch:<room>:<new_epoch>:<key_id>:<uid>:<ts>")}
```
- Кто публикует: первый участник, обнаруживший отсутствие ключа (или ротацию `needs_rotation`). Алгоритм (Ra):
  1. newEpoch = current+1, fresh key = 32 случайных байта;
  2. для каждого члена из `state.members` (и себя) — `lc_wrap_room_key(room_id, epoch, key, recipient_uid, recipient_dh_pub, ephemeral(32), nonce(12))` → envelope 93 байта;
  3. если среди получателей нет себя — отказ;
  4. publish; при 409 (чужой обогнал) — перечитать state.
- После publish себя же устанавливает ключ локально (`lc_install_raw_key`).

### POST /api/e2ee/room/grant — выдача ключа отставшим
Тело: `{"user_id": uid, "room_id": r, "epoch": e, "envelopes": [{user_id, envelope_b64}...], "timestamp_ms": ts, "signature": sig("e2ee_grant:<uid>:<room>:<epoch>:<ts>")}`
- Вызывает держатель ключа для `missing_member_ids`: `lc_wrap_installed_key(room_id, epoch, recipient_uid, recipient_dh_pub, ephemeral(32), nonce(12))` → envelopes. Ошибки глушатся (`.catch(()=>{})`).

### Расшифровка сообщений
- Текст сообщения — `ciphertext` (blob), клиент дергает `lc_decrypt_v2_blob(room_id, epoch, ciphertext)` → `{ok, text}`.
- Ротация: `needs_rotation=true` → новый epoch (publish), иначе — grant недостающим.

### Схема
```
Публикатор                            Получатель
-----------                           -----------
state = room_state(room)
key = random(32); key_id = key_id(key)
for m in members: env[m] = wrap_room_key(key, m.dh_pub)
publish(expected_epoch=current, epoch=current+1, envelopes)
install_raw_key(room, epoch, key)     state -> epochs -> unwrap_install_key(свой envelope)
                                      has_room_key(room, epoch) == true
grant(...) для missing_member_ids     тоже самое через unwrap
```

---

## 4. Сервисные эндпоинты (read-only проверено)

### GET /api/version
```json
{"version": "18f60d0e...-26c48", "min_web_proto": 2,
 "android": {"min_code": 4, "latest_code": 13, "latest_name": "0.9.3", "apk_url": "/api/download/android",
             "apk_sha256": "...", "apk_size": 18830753, "changelog": "..."},
 "ts_ms": ..., "proof_mac": "<hex>"}
```
`min_web_proto` — минимальная версия протокола WS-обфускации (2 = e2ee2). Клиент сверяет и делает reload при устаревании.

### GET /api/rpc/version
```json
{"available": true, "version": "0.1.10",
 "url": "/api/download/rpc-windows", "sha256": "...", "ed25519_sig": "...", "size_bytes": ...,
 "linux_available": true, "linux_url": "/api/download/rpc-linux", "linux_sha256": "...", "linux_ed25519_sig": "...", "linux_size_bytes": ...,
 "check_interval_secs": 900,
 "discord_app_id": "1587505761574068419",
 "discord_slide_interval_secs": 15,
 "discord_presence_slides": [{"details": "...", "state": "..."}, ...]}
```

### GET /api/telemetry/perf
- POST с gzip-JSON: `{taps, slow_taps, max_tap_ms, frames, drops, severe_drops, max_frame_ms, cls, usedJSHeapSize, dict, ev, native?}` — производительность UI. Никаких подписей.

### GET /api/fonts/nick
```json
{"fonts": [{"id": "press-start-2p", "label": "Пиксель 8-bit", "url": "/api/fonts/nick/<id>",
            "format": "woff2", "size_scale": 0.74, "letter_spacing": "0.02em", "weight": "400"}, ...]}
```
Варианты nick_font = значения `id` из этого списка.

### GET /api/ice
```json
{"ttl": 900, "ice_servers": [
  {"urls": ["stun:turn.bvnet.org:3478"]},
  {"urls": ["turn:turn.bvnet.org:3478?transport=udp", "turn:...tcp", "turns:...:5349?transport=tcp"],
   "username": "<ts>:<uid>", "credential": "<base64>"}]}
```
TURN-креды одноразовые (username содержит метку времени ~ttl 900 c). Требует cookie.

### GET /api/download/{android,rpc-windows,rpc-linux}
- Бинарники: `.apk`, `.exe`, linux-бинарь (curl-install: `--install` → systemd --user + Ed25519-автообновление).

### POST /api/workspace
- Подпись: `workspace:<uid>:<ts>`. Ответ `{"servers": [...]}`. У каждого сервера: `server_id, name, description, is_public, icon_file_id, banner_file_id, channels[], settings{}, extra{}` — `settings`/`extra` заполняются сервером (публичный канальный/system channel, permissions), клиент их только читает.

### GET /api/users/<id> и POST /api/users/resolve
- resolve: тело `{user_ids: [...]}` (без подписи! только cookie), ответ `{"users": {"<uid>": {...}}}`.
- Полный набор полей профиля (по фактическому ответу):
```
user_id, nick, display_name, bio, avatar_file_id,
banner_file_id, member_banner_file_id, user_tag, user_tag_icon_file_id,
nick_font, nick_effect ("custom" | id эффекта), nick_color, nick_color2,
nick_colors, nick_custom_css, thought, pronouns, profile_bg,
sound_pack, sound_volume (0..1), global_role, locale ("ru"|"en"), created_at_ms
```
- Ошибки `update_profile` по CSS: `invalid_custom_css`, `custom_css_too_long`, `custom_css_too_many_rules` + `detail {offset, length, line, column}`.

---

## 5. Сессии (сверка payload)

Всё как в клиенте:
- `POST /api/sessions/list` — тело `{user_id, session_id, timestamp_ms, signature}`; payload `sess_list:<uid>:<sid>:<ts>`.
- `POST /api/sessions/revoke` — payload `sess_revoke:<uid>:<sid>:<target_sid>:<ts>`.
- `POST /api/sessions/revoke-others` — payload `sess_revoke_others:<uid>:<sid>:<ts>`.
- Ответ list: `[{session_id, platform, device_name, ip_hint, online, is_current, created_at_ms}]`.

---

## 6. WebSocket (worker.js / lc.wasm)

Все бинарные фреймы упаковываются wasm-функциями (`lc_pack_*`), фрейм обфусцирован; ping — фиксированные байты `[0x81,0xa4,"Ping",0x81,0xa5,"ts_ms",0]` (websocket-frame с JSON `{ts_ms:0}`), раз в 15 с; watchdog закрывает если тишина >30 c.

### set_presence → `lc_pack_presence(code)`
Код = `pe`: **online=0, idle=1, dnd=2, invisible=3**. `offline` не отправляется (invible вместо него).

### set_activity → `lc_pack_activity(room_id, code)`
Код = `re`: **none=0, typing=1, sending_photo=2, sending_file=3, recording_voice=4, recording_video=5**.

### sync
- `sync_req`: `lc_pack_sync(room_id, after_seq:u64, limit=100)`
- `sync_digest`: `lc_pack_sync_digest(room_id, local_hash:u64, limit=200)`
- Ответ `sync_res` с `messages[], full_replace?`.

### Сообщения
- `send_chat`: `lc_pack_chat(client_msg_id, room_id, epoch, text, nonce12)`
- `edit_chat`: `lc_pack_edit(room_id, server_seq:u64, epoch, text, nonce12)`
- `delete_chat`: `lc_pack_delete(room_id, server_seq:u64)`

### Голос
- `voice_join`/`voice_leave`: `lc_pack_voice_join(channel_id)` / `lc_pack_voice_leave(channel_id)`
- `voice_state_set`: `lc_pack_voice_state(channel_id, muted:0/1, deafened:0/1, streaming:0/1)`

### p2p_signal (текстовые JSON поверх того же WS)
Kinds: `p2p_offer`, `p2p_answer`, `p2p_ice` (candidate), `p2p_ping`, `p2p_pong`, `p2p_stats`, `p2p_ws_req`, `p2p_ws_chunk`, `p2p_have_req`, `p2p_have_res`, `p2p_hist_req {room_id, req_id, before_seq, limit}`, `p2p_hist_res {added, hasMore, nextBeforeSeq, messages}`.

### Прочие события от сервера
`auth_ok {server_seq, user_id}`, `presence_snapshot {statuses[]}`, `presence_update`, `activity_update`, `error`, `deliver`, а также события в data-канале: `client_platform_snapshot/update`, `rich_presence_snapshot/update`, `profile_update`.

---

## 7. Чего нет в client.py (LightComm)

| Возможность | Эндпоинт/механика | Сложность |
|---|---|---|
| Регистрация | `GET /api/registration/status`, `POST /api/register` (payload `register:<uid>:<nick>`) | легко |
| QR-логин (обе стороны) | `/api/auth/qr/create`, `/claim/<t>`, `/session/create`, `/session/poll/<t>`, `/session/fulfill`; шифрование AES-128-GCM blob (IV 12b, ключ 16b base64url в QR); строки `lcqr:1:`, `lcqr:2:` | средне (нужен AES-GCM; python `cryptography` или node) |
| E2EE identity | `POST /api/e2ee/identity` (payload `e2ee_key:<uid>:<dh>:<ts>`), X25519 из seed (wasm `lc_dh_pubkey`) | нужен доступ к wasm-функции X25519 |
| E2EE комнаты | `/api/e2ee/room/state` (`e2ee_state:...`), `/publish` (`e2ee_epoch:...`), `/grant` (`e2ee_grant:...`); envelope 93 байта; `lc_wrap_room_key`, `lc_wrap_installed_key`, `lc_unwrap_install_key`, `lc_install_raw_key`, `lc_key_id`, `lc_decrypt_v2_blob` | сложно, но всё через существующий lc.wasm |
| Расшифровка E2EE-сообщений в fetch/listen | `e2ee_decrypt_v2_blob` | зависит от предыдущего |
| Сервисные | `/api/version` (обновления+min_web_proto), `/api/rpc/version`, `/api/fonts/nick`, `/api/ice` (креды с ttl) | легко |
| Presence/typing по WS | `lc_pack_presence(0..3)`, `lc_pack_activity(0..5)` | нужно расширить realtime.mjs |
| P2P-сигналинг | kinds `p2p_offer/answer/ice/ping/pong/stats/ws_*/have_*/hist_*` | опционально |
| Новые подписи | `register:<uid>:<nick>`, `qr_create:<uid>:<ts>`, `qr_fulfill:<uid>:<token>:<ts>`, `e2ee_key:<uid>:<dh>:<ts>`, `e2ee_state:<uid>:<room>:<ts>`, `e2ee_epoch:<room>:<epoch>:<key_id>:<uid>:<ts>`, `e2ee_grant:<uid>:<room>:<epoch>:<ts>` | тривиально |
| Поля профиля | `user_tag`, `locale`, `global_role`, `nick_colors`, `banner_*_file_id` в ответах get_user/resolve | тривиально |

Не вызывалось (read-only ограничение): fulfill/claim/publish/grant живьём не дёргались; формат ответов известен из декомпила.
