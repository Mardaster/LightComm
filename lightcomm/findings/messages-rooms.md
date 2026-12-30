# LightComm: сообщения и комнаты — полная карта форматов

Источник: декомпилированный фронтенд (`/tmp/opencode/lightcomm/app.js`, `worker.js`, `main.js`) + live-верификация curl/API-клиентом (2026-12-30). Всё, что помечено ✅, проверено реальными запросами.

---

## 1. Конверт сообщения (WS `deliver` / `sync_res`)

Поле `text` сообщения — **единственное место хранения контента**: и стикер, и опрос, и медиа упакованы в `text` как строка-префикс + JSON. Отдельных полей attachments/embeds/entities у сервера нет.

```
{
  "type": "deliver",           // или элемент messages[] в sync_res
  "server_seq": 381,            // int, монотонный в рамках комнаты
  "room_id": "dm:bot_...:u-...",
  "sender_id": "u-<masked>",
  "ts_ms": 1798639729907,       // int ms
  "edited_at_ms": 0,            // 0 = не редактировалось
  "text": "...",
  "epoch": 1,                   // эпоха E2EE-ключа комнаты
  "needs_key": true,            // только для E2EE-комнат: текст зашифрован
  "ciphertext_b64": "..."       // вместо text, если needs_key
}
```

✅ Проверено `fetch_messages`: в реальной истории приходят ровно `server_seq, sender_id, ts_ms, edited_at_ms, text, epoch` (плюс `room_id` в deliver).

Клиентский ID сообщения: `${room_id}:seq:${server_seq}` (id в IndexedDB); для pending — `client_msg_id` (UUID), который сервер возвращает в `ack`.

### События WS (обфусцированные бинарные фреймы lc.wasm, внутри JSON)

| type | направление | поля |
|---|---|---|
| `auth_ok` | S→C | `user_id`, `server_seq` (актуальный максимум комнаты) |
| `ack` | S→C | `client_msg_id`, `server_seq` — подтверждение отправки |
| `deliver` | S→C | конверт выше |
| `edited` | S→C | `room_id, server_seq, sender_id, edited_at_ms, text, epoch` (+needs_key/ciphertext_b64) |
| `deleted` | S→C | `room_id, server_seq` |
| `sync_res` | S→C | `room_id`, `messages:[конверты]`, `full_replace` (bool — клиент обрезает всё до min seq) |
| `presence_snapshot` | S→C | `statuses:[{user_id,status}]`, status ∈ `online\|idle\|dnd\|invisible` |
| `presence_update` | S→C | `user_id, status` |
| `activity_update` | S→C | `room_id, user_id, kind` — kind: `typing, sending_photo, sending_file, recording_voice, recording_video, none` |
| `error` | S→C | `code` (401), `message` (`session_revoked`) |
| `voice_snapshot` | S→C | `rooms:[{channel_id, participants:[{user_id,muted,deafened,streaming}]}]` |
| `e2ee_epoch_update` | S→C | `room_id` → клиент форсирует перекачивание ключей |

Клиент→сервер (упаковка через wasm):
- `lc_pack_chat(client_msg_id, room_id, epoch, text, nonce12)` — отправка
- `lc_pack_edit(room_id, server_seq, epoch, text, nonce12)`, `lc_pack_delete(room_id, server_seq)`
- `lc_pack_sync(room_id, after_seq, limit)` и `lc_pack_sync_digest(room_id, local_hash, limit)` — инкрементальная сверка: hash = FNV-1a-64 по (seq, edited_at_ms) последних 200 сообщений ✅ (алгоритм в app.js, `Cc`)
- `lc_pack_presence(code)` — код присутствия; `lc_pack_activity(room_id, code)` — **typing**: `none=0, typing=1, sending_photo=2, sending_file=3, recording_voice=4, recording_video=5`; typing отправляется с дебаунсом 2 c, сбрасывается в 0 при отправке
- `lc_pack_voice_join/leave(channel_id)`, `lc_pack_voice_state(channel_id, muted, deafened, streaming)`

Пинг: фиксированный бинарный фрейм `81 A4 "Ping" 81 A5 "ts_ms" 00` каждые 15 c; watchdog: нет данных 30 c → реконнект. Текстовые (не бинарные) фреймы WS — это passthrough JSON `p2p_signal`.

URL: `wss://host/ws?proto=2&sid=<32hex>&plat=web&dev=<UA>&ver=web`; авторизация — cookie `lc_app_gate`. **Важно:** `sid` должен совпадать с живой сессией аккаунта, иначе сервер отвечает `{"type":"error","code":401,"message":"session_revoked"}` ✅ (найдено и починено: `client.py::_realtime` теперь передаёт `LC_SID` = id самой новой сессии из `/api/sessions/list`).

---

## 2. Payload-типы внутри `text` (порядок разбора ровно такой)

Разбор: `__lc_reply__:` → `__lc_fwd__:` → один из типов ниже → иначе обычный текст. Вложенность: reply может оборачивать fwd, fwd — оборачивать payload.

### `__lc_reply__:{...}` (префикс 13 симв.)
```json
{"v":1,"reply_to":{"seq":360,"id":"<room>:seq:360","sender":"u-...","author":"display_name","type":"text","preview":"до 110 символов"},"body":"<текст ответа, может быть сам payload>"}
```
`preview` строится функцией fg: `↪ ` для forward, `☑ title` для чеклиста, `📊 Опрос/Викторина: question`, `🖼 Фото/Видео`, `🔒 Защищённое фото`, `🖼 Коллаж (N медиа)`, `🙈 Спойлер`, `📎 имя файла`; `||...||` → `█████`. reply_to.body хранит исходный payload (в т.ч. повторно reply→reply сворачивается в body).

### `__lc_fwd__:{...}` (префикс 11 симв.)
```json
{"v":1,"from_id":"u-...","from_name":"Display","from_nick":"nick","hidden_author":false,"body":"<innerText исходника>"}
```
`hidden_author:true` обнуляет from_* (анонимная пересылка).

### `__lc_poll__:{...}` (префикс 12 симв.)
```json
{"v":1,"id":"16 hex","question":"≤ ?","options":["2..10 вариантов"],"multiple":false,"anonymous":false,"quiz":false,"correct_idx":-1}
```
`multiple` принудительно false при `quiz`; `correct_idx` значим только для quiz (иначе −1). Варианты нормализуются trim+filter, максимум 10.

### `__lc_checklist__:{...}` (префикс 17 симв.)
```json
{"v":1,"id":"16 hex","title":"≤120","items":[{"id":"t1_ab12","text":"≤120"}],"allow_add":true,"allow_toggle":true}
```
items ≤ 30; id пунктов `t<н>_<4hex>`; валидатор требует title ИЛИ ≥1 item.

### `__lc_sticker__:{...}` (префикс 15 симв.)
```json
{"v":1,"id":"<file_id>","obj":"<object_key>","key":"b64","iv":"b64","sha256":"...","mime":"image/webp","anim":false,"size":12345,"w":0,"h":0,"ratio":"1:1","pack_id":"","pack_slug":"","emoji":""}
```
ratio ∈ `2:3|3:2|1:1` (иначе вычисляется из w/h).

### `__lc_media__:{...}` (префикс 13 симв.) — фото/видео/аудио/файл/кружок
```json
{"v":1,"id":"<file_id>","obj":"<uid>/<hex>.bin","key":"b64(32B)","iv":"b64(12B)","sha256":"...","mime":"image/webp","name":"img.webp","size":12345,"w":1920,"h":1080,"spoiler":false,"caption":"опц.","circle":false,"duration_ms":0,"expires_at_ms":<ts+30д>} 
```
Загрузка: контент шифруется AES-GCM (ключ 32Б, iv 12Б), `sha256` от **открытых** данных, PUT на presigned URL (`media_put:<uid>:<object_key>:<ts>`; для gdrive сервер возвращает финальный object_key). Лимит 20 МБ; изображения (кроме gif/svg) пережимаются в webp q=.86 до ≤1920px. Тип при рендере: `circle` → кружок (expires_at_ms = +30 дней), `image/*|video/*` → MEDIA, `audio/*` → VOICE, остальное → FILE.

### `__lc_protected_photo__:{...}` (префикс 23 симв.)
```json
{"v":1,"id":"","obj":"","key":"","iv":"","sha256":"","cipher_sha256":"","cipher_size":0,"cloud_expires_at_ms":<ts+24ч>,"mime":"image/webp","w":0,"h":0,"size":0,"caption":"","protected":true}
```
Загружается на отдельный защищённый бакет, в облаке живёт сутки (`cloud_expires_at_ms`).

### `__lc_collage__:{...}` (префикс 15 симв.)
```json
{"v":1,"items":[< media-объекты, ≥2 >],"caption":"","spoiler":false}
```
items — те же объекты, что у `__lc_media__` (id/obj/key/iv/...). Групповая загрузка фото по 10 в коллаж, одиночное фото идёт как `__lc_media__`.

### `__LC_ARTICLE__:{...}` (префикс 15 симв., ВЕРХНИЙ регистр!)
```json
{"v":1,"body":"до 32000 символов","title":"опц., ≤120"}
```
Режим «статья» композера; лимит обычного текста 2000 симв., статьи 32000.

### Инлайн-разметка
- Спойлер: `||текст||` → `<span class="msg-spoiler">`, раскрытие по клику. Другой markdown (жирный и т.п.) **не парсится** — `*bold*` хранится/показывается как есть ✅.
- Упоминания/ссылки — отдельной entity-модели нет; ссылки находятся регэкспом `https?:\/\/\S+` только для панели поиска.

---

## 3. REST комнат (`/api/rooms/<room_id>/...`)

Все POST — тело `{user_id, timestamp_ms, signature}` + поля ниже (Ed25519 от payload `<ts>`-строки; room_id в payload всегда в raw-виде, не url-encoded).

### GET `/interactions` (без подписи, только cookie) ✅
```json
{"reactions":{"90":{"👍":["u-<masked>"],"🔥":["u-<masked2>"]}},
 "pins":[],
 "polls":{"a7b33e6fa6424608":{"u-<masked2>":[2],"u-<masked3>":[0]}},
 "checklists":{"8e009257914e4625":{"seq":267,"owner_id":"u-<masked>","allow_add":true,"allow_toggle":true,"extra_items":[],"completed":{}}},
 "reads":{"u-<masked4>":366}}
```
`reactions` — ключи seq (строки), emoji→массив uid; `polls` — poll_id→{uid:[индексы опций]}; `checklists` — состояние: completed = {item_id: …}; `extra_items` — добавленные другими участниками пункты.

### POST `/reactions/toggle`
payload: `react:<uid>:<room>:<seq>:<emoji>:<ts>`; тело: `user_id, seq, emoji, timestamp_ms, signature` → ответ `{"reactions":{...}}` (полная карта emoji→uids для seq).

### POST `/pins/toggle`
payload: `pin:<uid>:<room>:<seq>:<ts>`; тело: `user_id, seq, timestamp_ms, signature` → `{"pins":[...],"pinned":true|false}`. pins — массив `{seq, ...}`.

### POST `/polls/vote`
payload: `poll_vote:<uid>:<room>:<poll_id>:<ts>`; тело: `user_id, poll_id (строка), options:[int], multiple:bool, timestamp_ms, signature` → `{"votes":{uid:[idx]}}`.

### POST `/checklists/toggle`
payload: `cl_toggle:<uid>:<room>:<cl_id>:<item_id>:<ts>`; тело: `user_id, checklist_id, seq, item_id, allow_add, allow_toggle, timestamp_ms, signature` → `{"state":{...}}`.

### POST `/checklists/add`
payload: `cl_add:<uid>:<room>:<cl_id>:<item_id>:<ts>`; тело: `user_id, checklist_id, seq, item_id="x_<8hex>", text, base_count (исходное кол-во items), allow_add, allow_toggle, timestamp_ms, signature` → `{"state":{...}}`.

### POST `/checklists/settings`
payload: `cl_cfg:<uid>:<room>:<cl_id>:<ts>`; тело: `user_id, checklist_id, seq, allow_add, allow_toggle, timestamp_ms, signature` → `{"state":{...}}`.

### POST `/read`
payload: `room_read:<uid>:<room>:<seq>:<ts>`; тело: `user_id, seq, timestamp_ms, signature`. Клиент отправляет автоматически при просмотре (дебаунс 320 мс) и при deliver в открытой комнате.

### GET `/commands` ✅
```json
{"ok":true,"result":[{"bot_id":"bot_<masked>","bot_nick":"mardaster23bot","bot_name":"Тестовый стенд","command":"ping","description":"reply pong"}]}
```
Использование slash-команд: клиент подставляет автодополнение из `/commands`, но **отправка — обычное сообщение** `"/ping"` через WS-чат ✅ (в DM бота отправлено, сервер/бот отвечают обычными deliver). Спец-обработка на клиенте только у `/addsticker` (открывает стикерпикер). DM-комната бота вернула пустой `result` — команды анонсируются ботом в каналах сервера.

### E2EE-REST (для комнат с шифрованием)
- POST `/api/e2ee/identity` — публикация DH-пубключа
- POST `/api/e2ee/room/state` — payload `e2ee_state:<uid>:<room>:<ts>` → `{e2ee_enabled, current_epoch, epochs:[{epoch,key_id_hex,envelope_b64,creator_pubkey_b64,creator_sig_b64,created_at_ms,created_by}], needs_rotation, missing_member_ids}`
- POST `/api/e2ee/room/publish` — payload `e2ee_epoch:<room>:<epoch>:<key_id_hex>:<created_by>:<created_at_ms>` (в подписи created_at_ms, не timestamp_ms!), тело: `user_id, room_id, expected_epoch, epoch, key_id_hex, envelopes:[{user_id,envelope_b64(93Б)}], timestamp_ms, signature`
- POST `/api/e2ee/room/grant` — payload `e2ee_grant:<uid>:<room>:<epoch>:<ts>`, тело: `user_id, room_id, epoch, envelopes, timestamp_ms, signature`
- Сигнатура редактирования через wasm не нужна — edit/delete идут WS-фреймами.

---

## 4. Живые примеры (получены из реальной истории) ✅

```json
{"server_seq": 378, "sender_id": "u-<masked>", "ts_ms": 1798639728072, "edited_at_ms": 0, "epoch": 1,
 "text": "__lc_poll__:{\"v\": 1, \"id\": \"af749afc9ded416b\", \"question\": \"API probe: poll\", \"options\": [\"да\", \"нет\"], \"multiple\": false, \"anonymous\": false, \"quiz\": false, \"correct_idx\": -1}"}

{"server_seq": 379, ... "text": "__lc_checklist__:{\"v\": 1, \"id\": \"16d7f83031564fbc\", \"title\": \"API probe: checklist\", \"items\": [{\"id\": \"t1_ab\", \"text\": \"пункт 1\"}], \"allow_add\": true, \"allow_toggle\": true}"}

{"server_seq": 380, ... "text": "__lc_reply__:{\"v\": 1, \"reply_to\": {\"seq\": 360, \"id\": \"dm:bot_<masked>:u-<masked>:seq:360\", \"sender\": \"bot_<masked>\", \"author\": \"bot\", \"type\": \"text\", \"preview\": \"...\"}, \"body\": \"API probe: reply\"}"}

{"server_seq": 381, ... "text": "||скрытый текст|| обычный"}
```
Сервер хранит payload-строку как есть (никакой валидации на сервере не видно — но клиент парсит строго).

---

## 5. Чего не хватает в `client.py`

1. **POST `/checklists/toggle|add|settings`** — отсутствуют целиком (payload `cl_toggle`/`cl_add`/`cl_cfg`). Это главная дыра: чеклисты интерактивны, а клиент не может ни отметить пункт, ни добавить, ни поменять настройки.
2. **`room_interactions`** реализован как POST с подписью, но веб-клиент делает **GET без тела** — текущий метод, вероятно, 404/405; нужен `GET /api/rooms/<id>/interactions` (парсинг reactions/pins/polls/checklists/reads).
3. **Конструкторы payload-типов**: нет хелперов `make_poll/make_checklist/make_reply/make_forward/make_media/make_sticker/make_collage/make_article` + разбор `parse_message(text)` (декомпозиция reply→fwd→payload→тип). Сейчас send_message умеет только голый текст.
4. **`/api/e2ee/**`** (identity/room/state/publish/grant) и обработка `needs_key`/`ciphertext_b64`/`epoch` в deliver — в E2EE-комнатах текст придёт зашифрованным.
5. **Typing/activity**: нет отправки `set_activity(room, code)` (typing=1 … 5, none=0) и `set_presence` — собеседники не видят «печатает…».
6. **`sync_digest`** (инкрементальная синхронизация по FNV-1a-хэшу последних 200 сообщений) — fetch каждый раз тянет всё.
7. **Медиа-пайплайн**: presign_put/get есть, но нет шифрования AES-GCM + sha256 + сборки `__lc_media__`/`__lc_sticker__` и скачивания/расшифровки чужих медиа. Нет загрузки стикерпаков (кроме list/add/remove/install: нет create/upload).
8. **`edited`/`deleted`/`ack`-обработка**: `edit_message`/`delete_message` возвращают сырой r без разбора; при отправке нескольких сообщений подряд нет сопоставления `client_msg_id`.
9. **Slash-команды**: нет метода «выполнить команду бота» (просто `send_message("/ping")` работает ✅, но нет парсинга GET /commands в удобный dict и ожидания ответа бота).
10. **`full_replace` в sync_res** игнорируется в `fetch_messages` (при флаге сервера клиент должен отбросить локальные сообщения ниже min seq).
11. Мелочь: `realtime.mjs` теперь требует `LC_SID` (починено в рамках этого исследования — иначе `session_revoked`); стоит держать стабильный sid на процесс, чтобы сервер не считал каждое соединение новой сессией.
