# LightComm Bot API — полный отчёт разведки

Дата: 2026-12-30. База: `https://chat.bvnet.org/bot/<TOKEN>/<method>`.
Токен: `lcbot_<id>:<secret>` (создаётся через @botfather, хранится в `/tmp/opencode/bot-token.txt`).

Ошибка авторизации: `401 {"ok":false,"error_code":401,"description":"invalid_bot_token"}`.
Формат ответа: `{"ok":true,"result":...}` либо `{"ok":false,"error_code":N,"description":"..."}`.
Ошибки десериализации (422) приходят в виде **сырого текста** serde: `Failed to deserialize the JSON body into the target type: missing field \`room_id\`` — это главный способ картировать поля.
Несуществующий метод: `404 asset not found` (любым глаголом). Неизвестные поля в JSON **игнорируются** (serde не запрещает), так что лишние параметры безвредны.

Методы бывают двух типов:
- **GET-only**: `getMe`, `getChat`, `getUpdates`, `getMyCommands`, `getStickerSet`, `getMyStickerSets` — POST даёт 405 (кроме getMe: POST `{}` → 405).
- **POST-only**: все send*/edit*/delete*/react/pin/markRead/команды/стикеры — GET даёт 405.

---

## 1. Работающие методы (проверено curl'ом)

### getMe — GET
```
GET /bot/T/getMe
→ {"ok":true,"result":{"bot_id":"bot_<masked>","nick":"mardaster23bot",
    "display_name":"Тестовый стенд","bio":null,"token_hint":"lcbot_…<masked>",
    "created_at_ms":1798629960741}}
```

### getChat — GET, query `room_id` (обязателен)
```
GET /bot/T/getChat?room_id=dm%3Abot_X%3Au-YYY
→ {"ok":true,"result":{"kind":"dm","can_send":true,"room_id":"dm:bot_X:u-YYY",
    "peer":{"user_id":"u-YYY","display_name":"Mardaster","nick":"mardaster"}}}
```
Для канала сервера:
```
→ {"kind":"text","can_send":true,"room_id":"general","name":"general",
    "permissions":8247,"server_id":"main","epoch":2}
```
Category-каналы тоже отвечают (`kind":"category"`). Чужая/несуществующая комната → `403 bot_not_in_dm` (для dm) или `403 room_not_accessible`.

### getUpdates — GET, query: `room_id` (обязателен), `after_seq`, `limit`
```
GET /bot/T/getUpdates?room_id=<room>&after_seq=0&limit=50
→ {"ok":true,"result":{
   "messages":[{"seq":382,"msg_type":"text","text":"/ping","sender_id":"u-...",
                "room_id":"...","ts_ms":...,"edited_at_ms":0,
                "reply_to":{...}?,"forward":{...}?,"payload":{...}?}],
   "interactions":{"reads":{"u-...":361},"pins":[],"reactions":{"367":{"👍":["u-..."]}},
                   "polls":{"<poll_id>":{"u-...":[0]}},"checklists":{}}}}
```
- **Нет настоящего long-polling**: `timeout`/`wait` игнорируются (ответ мгновенный, ~0.1 s при любом значении). Опрос — только циклом со своим sleep.
- `offset` игнорируется; правильный параметр — **`after_seq`** (возвращает сообщения с seq > after_seq; при after_seq=0 — последние ~10 сообщений, а не вся история).
- `limit` работает (limit=1 → 1 сообщение; максимум, похоже, обрезается до ~10–50). `before_seq`, `bogus` — игнорируются.
- Сообщение бота **не приходит** в его собственный after_seq-поток после edit (edit не даёт нового «события», меняется лишь текст при следующем полном чтении).
- Удалённое сообщение просто исчезает из выдачи.
- Включает и **сообщения самого бота** (sender_id = bot_id) — фильтровать по sender_id.
- `msg_type` встречаются: `text`, `poll`, `article`, `checklist`, `media`, `voice`, `circle`, `sticker`, `protected_photo`, `collage`, `file`, `encrypted` (по вики).
- Поля: `reply_to` (объект с seq/id/author/preview), `forward` (`from_id/from_nick/from_name/hidden_author`), `payload` (распарсенный poll/article/checklist/media). Сам `text` для служебных типов — строка `__lc_poll__:{...}` / `__lc_article__:{...}` / `__lc_checklist__:{...}` / `__lc_fwd__:{...}`.

### sendMessage — POST `{"room_id":"...","text":"..."}`
```
→ {"ok":true,"result":{"seq":367,"room_id":"...","sender_id":"bot_<masked>"}}
```
- `text` обязателен, 1..4000 символов (`400 text must be 1..4000 chars`; пустой → 400).
- `reply_to_seq` (число) — работает; `reply` — НЕ работает (игнор). Опционально `reply_preview` — текст превью ответа.
- Спойлеры — инлайн-разметкой `||скрытый||` внутри text.
- `parse_mode` — **не поддерживается** (поле игнорируется, разметка остаётся литеральной; работает только markdown-стиль `||spoiler||` и, видимо, `**bold**` в статьях).
- Чужая комната → `403 bot_not_in_dm`; в канал сервера, куда бот добавлен, писать можно (проверено на `general`).

### editMessage — POST `{"room_id","seq","text"}`
```
→ {"ok":true,"result":true}; в getUpdates после этого seq имеет новый text и edited_at_ms>0
```
Ошибки: `403 message not found` (нет seq), `403 forbidden: cannot_edit_foreign_message` (чужое сообщение).

### deleteMessage — POST `{"room_id","seq"}`
```
→ {"ok":true,"result":true}
```
Ошибки: `403 message not found`, `403 forbidden: cannot_delete_foreign_message`.

### forwardMessage — POST `{"from_room_id","to_room_id","seq",[hide_author]}`
```
→ {"ok":true,"result":{"seq":...}} — в getUpdates: msg_type text, forward:{from_id,...},
   text = __lc_fwd__:{...}
```
Поле называется **`hide_author`** (в доке), но принят и `hidden_author` в теле forward-структуры. Проверено: forward в ту же комнату работает.

### sendPoll — POST `{"room_id","question","options":[2..10],[multiple],[anonymous],[quiz],[correct_idx]}`
```
→ {"ok":true,"result":{"seq":...}}; в getUpdates msg_type=poll,
   payload={"question","options":[...],"id":"63cb493e6ac437c7","multiple","anonymous","quiz","correct_idx","v":1}
```
Ошибки: `400 question and >= 2 options required` (при 1 опции), 422 без question.

### sendArticle — POST `{"room_id","title","body"}`
```
→ seq...; в getUpdates msg_type=article, payload={"title","body","v":1}
```
До 32 000 символов body (по вики). Markdown в body рендерится клиентом.

### sendChecklist — POST `{"room_id","title","items":[...],[allow_add],[allow_toggle]}`
```
→ seq...; msg_type=checklist, payload={"id":"de7bf71028b9c6c5","items":[{"id":"t1_34c7","text":"one"}],"allow_add","allow_toggle","v":1}
```
### addChecklistItem — POST `{"room_id","checklist_id","seq","text"}`
```
→ {"ok":true,"result":{"checklist_id":"...","state":{"seq","owner_id","extra_items":[{"id":"b_...","text","added_by","added_at_ms"}],"completed":{},"allow_add","allow_toggle"}}}
```
### toggleChecklistItem — POST `{"room_id","checklist_id","seq","item_id"}`
```
→ {"ok":true,"result":{"checklist_id","state":{"completed":{"t1_34c7":{"at_ms","by":...}},...}}}
```
(Работает даже при allow_toggle=false — бот владелец чеклиста.)

### react — POST `{"room_id","seq","emoji"}`
```
→ {"ok":true,"result":{"👍":["u-..."],"🔥":["bot_..."]}} — полная карта реакций сообщения
```
(имя метода `react`, НЕ `setReact`/`toggleReact`).

### pinMessage — POST `{"room_id","seq"}`
```
→ {"ok":true,"result":{"pinned":true,"pins":[{"seq":367,"pinned_at_ms":...,"pinned_by":"bot_..."}]}}
```
Повторный вызов, видимо, открепляет (toggle, как в юзер-API).

### markRead — POST `{"room_id","seq"}`
```
→ {"ok":true,"result":{"seq":367,"advanced":true}}
```
Продвигает read-маркер **бота** (виден в interactions.reads). Слишком большой seq принимается (advanced к 99999). Без `seq` → 422.

### uploadMedia — POST `{"data_b64","mime","name",[purpose],[w],[h],[duration_ms]}`
```
→ {"ok":true,"result":{"v":1,"id":"e7535b0d...","obj":"gd:1qQKm6on...",
    "key":"8q+k1TL4...","iv":"ebZcSq7Huk+dcw2o","sha256":"41hyqnPp...",
    "mime":"image/png","name":"probe.png","size":70}}
```
purpose: `standard` (по умолчанию) | `circle` | `sticker` | `protected`. Лимит 15 MB, 10 файлов/мин.
`purpose=protected` упал с `502 gdrive_upload: ... googleapis.com` — серверная интеграция с Google Drive на момент теста сломана (не ошибка формата).
Мета-объект этого результата передаётся в send* методы как `media` / `voice` / `video_note` / `photo` / `sticker` / элемент `items`.

### sendMedia — POST `{"room_id","media":<meta>,[caption],[spoiler],[circle],[duration_ms]}`
```
→ seq...; msg_type=media, payload = meta + caption
```
### sendVoice — POST `{"room_id","voice":<meta>,[duration_ms],[caption],[spoiler],[as_music]}`
Структура meta: `{id,obj,key,iv}` — строго, всё обязательное (система подсказывала поля по одному: id → obj → key → iv). С фейковым obj (не из uploadMedia) — отправилось, но это баг/послабание; с чужим obj → `400 foreign_media_obj`.
### sendVideoNote / sendCircle (алиас) — POST `{"room_id","video_note":<meta purpose=circle>,[duration_ms],[spoiler]}`
### sendProtectedPhoto — POST `{"room_id","photo":<meta purpose=protected>,[caption],[reply_to_seq]}` — требует purpose=protected (`400 upload photo via uploadMedia with purpose='protected' first`).
### sendCollage — POST `{"room_id","items":[2..10 меты],[caption],[spoiler]}`
### sendSticker — POST `{"room_id", ...}` — два режима:
- из пака: `{"pack":"<slug>","sticker_id":"<id-строкой>","emoji"?}` → seq...
- загруженный: `{"sticker":<meta + w,h,ratio:"1:1"|"2:3"|"3:2",emoji>}`
Ошибки: 400 `provide either 'sticker' object or ('pack' + 'sticker_id')`; 404 `sticker_pack_not_found`; sticker_id — **строка**, не число (422).

### Стикерпаки бота
- `getMyStickerSets` GET → список паков бота
- `createStickerSet` POST `{"slug","title"}` → `{pack_id":"sp_...","slug","title","stickers":[],...}`
- `getStickerSet?name=<slug_or_id>` GET → пак
- `addStickerToSet` POST `{"pack_id","sticker":<meta>,"anim"?,"w"?,"h"?,"ratio"?,"emoji"?}` → пак с добавленным стикером (w/h проставились 512/512 автоматически)
- `removeStickerFromSet` POST `{"pack_id","sticker_id"}` → пак без стикера
- `renameStickerSet` POST `{"pack_id","title"}` → пак с новым title
- `deleteStickerSet` POST `{"pack_id"}` → `true`

### getMyCommands — GET
```
→ {"ok":true,"result":[{"command":"ping","description":"reply pong"},...]}
```
Команды подтягиваются в Tab-Complete комнаты (подтверждено через юзер-API `/api/rooms/<room>/commands`).

### setMyCommands — POST `{"commands":[{"command","description"},...]}`
```
→ {"ok":true,"result":[<те же команды>]}
```
Валидация: `400 invalid input: Имя команды: 1..32 символов (a-z, 0-9, _)` (кириллица запрещена). Пустой список очищает команды.

---

## 2. Существуют, но не реализованы в Telegram-стиле (методы-приманки)

Проверены и **отсутствуют** (404 asset not found): setWebhook/getWebhookInfo/deleteWebhook, logOut, close, answerCallbackQuery, editMessageText/Caption/ReplyMarkup, deleteMessages, copyMessage, pinChatMessage/unpinChatMessage, getChatAdministrators, getChatMember(s)(Count), sendPhoto/Document/Video/Audio/Animation/Location/Venue/Contact/Dice/ChatAction/MediaGroup, getFile/downloadFile, setChat*, ban/unban/restrict/promote, leaveChat, createInvoiceLink, answerInlineQuery, setChatMenuButton, getUser*, getMyName/Description, звёзды/инвойсы, инвайт-линки, бизнес и игры, `createBot`/`newBot`/`revokeToken` и прочие HTTP-версии botfather-команд.

Итого Bot API — это **не** Telegram-совместимый API, а собственный набор: `getMe, getChat, getUpdates, getMyCommands, setMyCommands, sendMessage, editMessage, deleteMessage, forwardMessage, sendArticle, sendPoll, sendChecklist, addChecklistItem, toggleChecklistItem, react, pinMessage, markRead, uploadMedia, sendMedia, sendVoice, sendVideoNote(sendCircle), sendProtectedPhoto, sendCollage, sendSticker, createStickerSet, addStickerToSet, removeStickerFromSet, renameStickerSet, deleteStickerSet, getStickerSet, getMyStickerSets`.

---

## 3. Модель доступа и комната-модель

- Бот видит только комнаты, где он участник: свои ЛС (`dm:<bot_id>:<user_id>`, создаёт пользователь через dm_open) + серверы, куда добавлен (на `main` добавляется автоматически, канал `general` — работает).
- Чужие ЛС → `403 bot_not_in_dm`; произвольные комнаты → `403 room_not_accessible`. Отправить «с улицы» нельзя.
- `room_id` должен передаваться **URL-encoded** в query (`:` → `%3A`).
- E2EE-комнаты (epoch>=2) для forward запрещены (по вики).

## 4. Rate limits (официально, со страницы /docs/bots — требует cookie юзера)

| Контур | Лимит | Burst | При 429 |
|---|---|---|---|
| Глобально на бота | 30 req/s | 40 | `Retry-After` + `{"error_code":429,...,"retry_after":2}` |
| Отправка в одну комнату | 1 msg/s | 5 | Retry-After |
| uploadMedia | 10 файлов/мин (≤15 MB) | 10 | Retry-After |
| Интерактив (реакции/пины/чеклисты) | 20/мин | 20 | Retry-After |

## 5. Создание ботов (@botfather) — flow подтверждён из истории ЛС

Команды botfather: `/newbot`, `/mybots` (до 20 ботов на юзера), `/revoke @nick`, `/setname @nick Имя`, `/setbio @nick Текст`, `/addtoserver @nick <server_id>`, `/deletebot @nick`, `/wiki`, `/help`, `/cancel`.
Flow /newbot: имя display_name → nick (a-z0-9_, **обязан заканчиваться на "bot"**) → выдача токена `lcbot_<id>:<secret>` (показывается один раз) + автодобавление на main. Официальная док-страница: `https://chat.bvnet.org/docs/bots` (HTML, требует user-cookie; без неё `403 auth required`).

---

## 6. Чего НЕТ в нашем клиенте (lightcomm/client.py)

В клиенте нет ни одного bot-метода (только curl-пример в INSTRUCTIONS.md). Стоит добавить класс `LightCommBot` (токен, без подписей и cookie):

1. Ядро: `getMe`, `getChat`, `getMyCommands`, `setMyCommands`.
2. Сообщения: `sendMessage` (+reply_to_seq/reply_preview/спойлеры), `editMessage`, `deleteMessage`, `forwardMessage`.
3. Контент: `uploadMedia` (data_b64 → meta), `sendMedia`, `sendVoice`, `sendVideoNote`/`sendCircle`, `sendProtectedPhoto`, `sendCollage`, `sendSticker`.
4. Интерактив: `sendArticle`, `sendPoll`, `sendChecklist`, `addChecklistItem`, `toggleChecklistItem`, `react`, `pinMessage`, `markRead`.
5. Стикеры: `createStickerSet`, `addStickerToSet`, `removeStickerFromSet`, `renameStickerSet`, `deleteStickerSet`, `getStickerSet`, `getMyStickerSets`.
6. Получение: `getUpdates(room_id, after_seq, limit)` + helpers: фильтрация `sender_id != bot_id`, отслеживание `after_seq` максимумов, разбор `payload`/`__lc_*__`-префиксов, retry на 429 (Retry-After).

Нюансы для реализации:
- POST-методы принимают JSON; GET — query; перепутанный глагол → 405.
- 422-ошибки приходят как **plain text** serde, не как `ok:false` JSON — парсить отдельно.
- Нет webhooks и нет long-polling: только активный polling getUpdates.
- `parse_mode` не существует; форматирование — спойлеры `||...||` в text и markdown в статьях.
- Room-id всегда с двоеточиями → urlencode.
- `sticker_id` и большинство id — строки.
- Бот-сообщения приходят в getUpdates наравне с пользовательскими.
- Rate: 1 msg/с на комнату — нужен троттлинг при рассылках.
