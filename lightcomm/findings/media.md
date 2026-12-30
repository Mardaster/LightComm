# LightComm медиа-пайплайн (chat.bvnet.org) — полная реконструкция

Источники: декомпилированный фронтенд `/tmp/opencode/lightcomm/app.js` + живая верификация
(presign-put → PUT → presign-get → GET → расшифровка) от 2026-12-30.

## 1. Общая модель

Все медиа сквозно шифруются на клиенте (E2EE): сервер хранит только AES-GCM-шифротекст
как `application/octet-stream` в `.bin`. Ключи и iv передаются **внутри текста сообщения**
в служебных envelope-префиксах:

| Тип сообщения | Префикс | Содержимое JSON |
|---|---|---|
| медиа/файл/голос/кружок | `__lc_media__:` | `{v:1, id, obj, key, iv, sha256, mime, name, size[, w, h, spoiler, caption, circle, duration_ms, expires_at_ms]}` |
| защищённое фото | `__lc_protected_photo__:` | то же + `cipher_sha256, cipher_size, cloud_expires_at_ms` |
| коллаж | `__lc_collage__:` | `{v:1, items:[<media>...], caption, spoiler}` (≥2) |
| стикер | `__lc_sticker__:` | `{id, obj, key, iv, sha256, mime, anim, w, h, ratio, emoji, pack_id, pack_slug}` |

- `id` (=`file_id`) — `crypto.randomUUID().replace(/-/g,"")` (32 hex).
- `key` — 32 байта (AES-256), `iv` — 12 байт, оба в base64 (`btoa` над сырыми байтами).
- `sha256` — hex SHA-256 **открытого** текста; `cipher_sha256` — от шифротекста (protected).
- Расшифровка: AES-256-GCM, key/iv из base64, AAD отсутствует (None). Проверка sha256 после decrypt.

## 2. presign-put

`POST /api/media/presign-put`, JSON-тело:
```json
{"user_id":"<uid>","object_key":"<obj>","timestamp_ms":<ms>,"signature":"<ed25519 b64>"}
```
Подпись (payload): `media_put:<uid>:<object_key>:<timestamp_ms>` — Ed25519, b64. Cookie обязателен.

Ответ (живой пример):
```json
{"url":"/api/media/gd-put/<obj_с_ underscores>?exp=1798639925&sig=<hex>",
 "object_key":"u-<masked>/2a68...e86c.bin",
 "expires_in":300,"mode":"gdrive"}
```
- Относительный `url` начинается с `/` — клиент резолвит против origin.
- `mode` сейчас `"gdrive"` (бэкенд-прокси). Был и S3: presign-get того же объекта вернул
  `mode:"s3"` и абсолютный URL Backblaze B2 (`s3.eu-central-003.backblazeb2.com/lightcomm-media-bv/...`,
  SigV4, `X-Amz-Expires=600`). Т.е. режим определяется бэкендом, код должен поддерживать оба.
- `expires_in`: 300 у put, 600 у get.
- **Важно (gdrive)**: после успешного PUT тело ответа `{"object_key":"gd:<id>"}` содержит
  канонический object_key — в envelope надо писать **его**, а не исходный
  (`gdrive_missing_object_key` — ошибка клиента, если его не вытащили).

### Формат object_key (проверено)
Сервер принимает только ключи со своим user_id, шаблоны:
- `<uid>/<uuid32>.bin` — обычные файлы/фото/голосовые/кружки
- `stickers/<uid>_<unix>_<uuid32>.bin` — стикеры
- `protected/<uid>_<unix>_<uuid32>.bin` — защищённые фото
- `circles/<uid>_<unix>_<uuid32>.bin` — видеокружки

`<uid>` — реальный user_id отправителя; расширение может быть и `.png` (не валидируется жёстко).
Чужой префикс, `../`, произвольные пути → `403 invalid_object_key`.

## 3. Загрузка

`PUT <url>` с телом = **raw шифротекст** (AES-GCM). Специальных заголовков нет
(XHR/fetch без Content-Type — `yf()` использует XHR, protected/stickers — fetch без headers).
Прогресс — через `xhr.upload.onprogress`. Не 2xx → `media_upload_failed_<status>`.

Порядок на клиенте (функция Gf, app.js ~1385): сжатие изображений (>1920px → webp q=0.86,
лимит 20 MB) → sha256 открытого текста → AES-GCM encrypt (key 32B, iv 12B случайные) →
кэш в IndexedDB `media_cache` → presign-put → PUT → (gdrive: взять object_key из ответа) →
собрать envelope `__lc_media__:`.

### Python-пример (проверен, roundtrip ok)
```python
import os, time, uuid, json, urllib.request
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from lightcomm.client import LightComm

lc = LightComm(); lc.login()
uid = lc.uid
fid = uuid.uuid4().hex
obj = f"{uid}/{fid}.bin"

presign = lc.media_presign_put(obj)          # подпись media_put:<uid>:<obj>:<ts>
url = presign["url"]
if url.startswith("/"): url = lc.base + url

key, iv = os.urandom(32), os.urandom(12)
plain = open("file.bin", "rb").read()
ct = AESGCM(key).encrypt(iv, plain, None)
resp = urllib.request.urlopen(urllib.request.Request(url, data=ct, method="PUT"), timeout=30)
final_obj = obj
try:                                          # gdrive-режим
    final_obj = json.loads(resp.read() or "{}").get("object_key", obj)
except ValueError:
    pass

import base64, hashlib
envelope = "__lc_media__:" + json.dumps({
    "v": 1, "id": fid, "obj": final_obj,
    "key": base64.b64encode(key).decode(), "iv": base64.b64encode(iv).decode(),
    "sha256": hashlib.sha256(plain).hexdigest(),
    "mime": "application/octet-stream", "name": "file.bin", "size": len(plain),
})
# envelope отправляется как текст сообщения (WS)
```

curl-эквивалент:
```bash
# 1) presign (тело собирается client.py: user_id/timestamp_ms/signature)
curl -s -X POST https://chat.bvnet.org/api/media/presign-put \
  -H 'Content-Type: application/json' -b cookie.txt -d '{...}'
# 2) PUT raw шифротекста
curl -X PUT "$url" --data-binary @cipher.bin
```

## 4. presign-get и скачивание

`POST /api/media/presign-get`, тело идентично + опционально `"nostore": true`.
Подпись: `media_get:<uid>:<object_key>:<timestamp_ms>`.

Ответ: `{"url":..., "object_key":..., "expires_in":600, "mode":"s3"|"gdrive"}`.
- `mode:"s3"` → абсолютный URL B2 (SigV4), качается `fetch` с cookie сайта не нужен (credentials omit у protected).
- `mode:"gdrive"` → `/api/media/gd/<gd:id>?exp=...&sig=...` на самом сайте.
- `nostore:true` используется при скачивании «защищённых» фото — вероятно, чтобы прокси
  не кэшировал ответ (в gdrive-режиме add `cache:"no-store", credentials:"omit"` на клиенте).

Скачивание: GET url → bytes → AES-GCM decrypt(key, iv) → проверка sha256 → Blob(mime).
Ошибка скачивания: `s3_download_failed_<status>`; расхождение хэша: `media_integrity_mismatch`.

Проверенный roundtrip: 47-байтный файл, gdrive PUT → `gd:...`, presign-get (mode gdrive,
`/api/media/gd/<id>?exp&sig`) → decrypt → байт-в-байт совпало. `nostore:true` работает.

## 5. Аватары / баннеры (НЕ через media!)

Загружаются как **base64 внутри `POST /api/profile/update`** (подпись `update_profile:<uid>:<ts>`):
- `avatar_base64` — чистый base64 без data:-префикса (FileReader.readAsDataURL, берётся часть после запятой)
- `banner_base64` + `banner_static_base64` (анимированные баннеры: GIF/WEBP + статичный кадр)
- `member_banner_base64` + `member_banner_static_base64`
- `user_tag_icon_base64`

Сервер сам кладёт картинку и возвращает `avatar_file_id`, `banner_file_id`,
`member_banner_file_id`, `user_tag_icon_file_id`. Отображение — просто
`GET /api/avatars/<file_id>` (функция `Ca(a) = ta("/api/avatars/" + encodeURIComponent(a))`),
используется как `src` у `<img>`. Аналогично у серверов: `icon_base64`, `banner_base64`
в `POST /api/servers/<id>/update` → `icon_file_id`.

## 6. Голосовые сообщения

Запись (Gm, app.js ~1751):
- `MediaRecorder`, `audioBitsPerSecond: 24000`, mono, echoCancellation/noiseSuppression/autoGainControl.
- Выбор mime: `audio/webm;codecs=opus` → `audio/ogg;codecs=opus` → `audio/webm` → `audio/mp4`.
- `start(1000)` (чанки по 1 с); если длительность < 400 мс — отмена.
- Имя файла: `voice-<Date.now()>.<webm|ogg|m4a>` (расширение по mime).

Отправка: голосовой — это обычный `__lc_media__` envelope с `mime` вида `audio/*`
(классификатор Wf: mime `audio/` → тип VOICE). Отдельного `__lc_voice__` префикса нет;
duration_ms используется только у кружков (`circle`). Волновая форма в сообщении не
хранится — UI рисует 38 статичных «баров» и дорисовывает при воспроизведении
(`voice-wave-bar`, высоты динамические). Т.е. payload = стандартный медиа-envelope;
`name` = `voice-...webm`, `size` = bytes расшифрованного аудио.

## 7. Стикеры

- Загрузка стикера (`cm`, app.js ~1714): image → webp ≤512px q=0.92 (или GIF/WEBP-anim,
  видео ≤8 MB ≤10 c), лимит 2 MB; object_key `stickers/<uid>_<unix>_<uuid>.bin`;
  AES-GCM как обычно; локальная запись в IndexedDB store `stickers`.
- Метаданные стикера в паке: `{id: file_id, obj, key, iv, sha256, mime, anim, size, w, h, ratio, emoji, added_at_ms}`.
- Пак-эндпоинты (все подписаны `sp_*:<uid>:...:<ts>`):
  - `POST /api/stickers/packs/list` (`sp_list:<uid>:<ts>`) → `{packs:[...]}`
  - `POST /api/stickers/packs/<pack_id>/add` — тело: `{user_id, sticker:{...}, timestamp_ms, signature}`
  - `POST /api/stickers/packs/<pack_id>/remove` — `{user_id, sticker_id, timestamp_ms, signature}` (payload `sp_remove:<uid>:<pack_id>:<sticker_id>:<ts>`)
  - `POST /api/stickers/packs/<pack_id>/install` (`sp_install:<uid>:<pack_id>:<ts>`, nick без @)
  - `POST /api/stickers/packs/<pack_id>/uninstall` (`sp_uninstall:<uid>:<pack_id>:<ts>`)
- Отправка стикера = текст `__lc_sticker__:{...}`; получатель качает через presign-get + decrypt.
- Бот `stickers`: установка чужих паков через ЛС с ботом `stickers` (`dm_open` на ник `stickers`).

## 8. IndexedDB (lightcomm_v1, v6)

Stores: `messages`, `outbox`, `keys`, `media_cache` (keyPath file_id), `stickers` (file_id),
`protected_vault` (file_id).
- `media_cache`: расшифрованные blob'ы всех скачанных медиа; лимит 512 MB (localStorage
  `lc_media_cache_limit_mb`), TTL 30 дней (`lc_media_cache_ttl_days`); вытеснение по
  last_accessed_at. Категории для статистики: images/videos/voice/gifs/other по mime.
- `protected_vault`: шифротекст защищённых фото (как получен), лимит жёстко 128 MB.
- При отправке blob кладётся в кэш ещё до upload (ключ = file_id).
- P2P-фолбэк: если presign-get недоступен, файл запрашивают у пиров по WebRTC DataChannel
  (`p2p_have_req`), ≤3 MB или WS-чанки по 256; сравнивают size/sha256.

## 9. Защищённые фото (нюансы)

- Только image/, 1920px cap, webp q=0.88. object_key `protected/<uid>_<unix>_<uuid>.bin`.
- В envelope дополнительно `cipher_sha256`, `cipher_size`, `cloud_expires_at_ms = now+24h`.
- Облачная копия живёт 24 часа; после — 404/502, скачивание только P2P от отправителя.
- Скачивание: `fetch(url, {cache:"no-store", credentials:"omit"})` + presign-get с `nostore:true`.
- Ключи обнуляются в памяти после использования (`fill(0)`).

## 10. Чего НЕТ в client.py

1. **Полного media-цикла**: есть только `media_presign_put/get`, но нет:
   - resolve относительного `url` против base;
   - обработки `mode` (gdrive/s3) и, главное, **извлечения `object_key` из тела ответа PUT**
     (`gd:<id>`) в gdrive-режиме — без этого скачивание вернёт 404;
   - самих HTTP PUT/GET (raw тело, без Content-Type).
2. **E2EE-хелперов**: AES-256-GCM encrypt/decrypt, генерация key/iv, base64 key/iv,
   sha256-проверка, сборка/парсинг envelope `__lc_media__` / `__lc_sticker__` / collage / protected.
3. **send_message с медиа**: `send_message` принимает только текст — нет отправки envelope
   (медиа уходит обычным WS-сообщением с текстом-префиксом, так что достаточно расширить
   send_message, но удобнее иметь `send_media(room, path, mime)`).
4. **Аватаров**: в `update_profile` docstring поля перечислены, но нет удобных методов
   `set_avatar(path)` (чтение → base64 → avatar_base64) и нет `download_avatar(file_id)`
   (`GET /api/avatars/<id>` — сейчас только `avatar_url()`-конструктор строки).
5. **Голосовых**: нет записи/сборки voice-файла (mime webm/opus 24 kbps) и отправки его как media.
6. **Стикеров**: нет загрузки своего стикера (`sp_add` с full sticker-метаданными) и нет
   скачивания стикера по envelope (presign-get + decrypt).
7. **Кэш-логики**: P2P-фолбэк и IndexedDB-кэш — клиентские вещи, для скриптов не нужны,
   но `nostore=True` для presign-get стоит обнажить в методе.

Верификационные артефакты: `/tmp/opencode/lc_media_test.py`, `lc_media_test2.py`,
`lc_media_prefix.py` (prefix-матрица OK/FAIL). Профиль не менялся.
