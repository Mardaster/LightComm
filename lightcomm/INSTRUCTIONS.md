# Полная инструкция: LightComm User API Client

Полный программный контроль над аккаунтом **chat.bvnet.org** из Python: профиль, сессии, ЛС, серверы, каналы, роли, реакции, пины, голосования, активности, стикеры, медиа. Плюс Bot API для отправки сообщений.

---

## 1. Состав проекта

```
/home/Projects/LightComm/lightcomm/
├── client.py        # основной клиент (Python 3.10+, без pip-зависимостей)
├── signer.mjs       # подписант Ed25519 через WASM сайта (нужен Node.js)
├── lc.wasm          # WASM-модуль, скачанный с chat.bvnet.org (криптоядро сайта)
├── seed.bin         # ТВОЙ ключ восстановления, 32 байта — секрет!
├── .session.json    # кэш cookie + профиль (создаётся сам)
├── __init__.py
└── README.md
```

**Требования:** Node.js в PATH (для подписей), Python 3.10+. Ничего устанавливать не нужно — только стандартная библиотека.

---

## 2. Как это работает (принцип)

LightComm не использует пароли и токены в привычном виде:

1. **Ключ восстановления (seed)** — 32 случайных байта. Это твой Ed25519-ключ identity. Из него выводится:
   - Ed25519-ключ подписи запросов (`lc_pubkey` в WASM);
   - X25519-ключ для E2EE-шифрования (`lc_dh_pubkey`).

2. **Вход**: подписываешь строку `login:<миллисекунды>`, отправляешь на `POST /api/login`:
   ```json
   {"pubkey_ed25519": "<base64>", "timestamp_ms": 123, "signature": "<base64>"}
   ```
   Сервер проверяет подпись по публичному ключу, привязанному к аккаунту, и отдаёт httpOnly-cookie `lc_app_gate` на 30 дней + твой профиль.

3. **Каждый важный запрос** требует подписи своего формата (см. раздел 7). В теле всегда лежат `user_id`, `timestamp_ms`, `signature`. Опоздание/время вперёд → ошибка `bad_signature`.

4. **Подписи делает `lc.wasm`** — та же библиотека, что в браузере (`lc_init(seed)` → `lc_sign(payload)`). Этим занимается `signer.mjs`, клиент вызывает его через `node`.

5. **Cookie кэшируется** в `.session.json` — повторный `login()` при каждом запуске не нужен.

### Откуда взят seed и почему это законно

Seed лежит в **твоём собственном** браузере: Firefox IndexedDB → база `lightcomm_v1` → object store `keys` → запись `identity` (поле `seed`). Извлечение: база копируется из профиля, 32 байта вырезаются из Squirrel-блоба и проверяются криптографически — `lc_dh_pubkey(seed)` должен совпасть с `lc_e2ee_id_pub_v2` из localStorage (`<dh-key>). Совпало — значит seed подлинный.

⚠️ **seed.bin = полный доступ к аккаунту** (даже без пароля). Не коммить его, не копировать в чаты. Утечка = кто угодно читает твои ЛС и пишет от твоего имени.

---

## 3. Быстрый старт

```bash
cd /home/Projects/LightComm

# CLI-проверка: логин + профиль
python3 -m lightcomm.client

# любой метод как CLI:
python3 -m lightcomm.client dm_list
python3 -m lightcomm.client workspace
python3 -m lightcomm.client sessions_list
```

```python
from lightcomm.client import LightComm

lc = LightComm()
me = lc.login()                     # вход (или кэш) + полный профиль
print(me["nick"], me["display_name"])
```

Конструктор:

```python
LightComm(
    seed=b"...",                    # свой seed; иначе берётся seed.bin
    base="https://chat.bvnet.org",  # другой сервер LightComm, если появится
    session_file="путь.json",       # свой кэш-cookie (по умолчанию .session.json)
)
```

---

## 4. Полный список методов

### 4.1 Вход и сессии

| Метод | Что делает |
|---|---|
| `lc.login()` / `lc.me()` | Вход по seed, возвращает профиль. Кэшируется. `force=True` — перелогин |
| `lc.sessions_list()` | Все активные сессии (устройства, IP, online) |
| `lc.sessions_revoke(session_id)` | Отозвать конкретную сессию |
| `lc.sessions_revoke_others()` | Разлогинить все **другие** устройства |

Пример ответа sessions_list:
```json
[{"session_id": "9e5d...", "platform": "web", "device_name": "Firefox · Linux",
  "ip_hint": "95.31.244.208", "online": true, "is_current": false}]
```

### 4.2 Профиль

| Метод | Что делает |
|---|---|
| `lc.update_profile(**fields)` | Обновить любые поля профиля |
| `lc.get_user(user_id)` | Профиль другого пользователя (или None, если нет) |
| `lc.resolve_users([ids])` | Массовое получение профилей по user_id |

Поля `update_profile` (проверенные + поддерживаемые клиентом):
- `display_name`, `bio`, `pronouns`, `thought`
- `nick_color`, `nick_color2` (градиент), `nick_effect`, `nick_font`, `nick_custom_css`
- `profile_bg`, `sound_pack`, `sound_volume` (0..1)
- `avatar_base64`, `banner_base64`, `member_banner_base64`, `member_banner_static_base64`
- `user_tag_icon_base64`

```python
lc.update_profile(bio="привет", nick_color="#ff79c6", nick_color2="#58a6ff",
                  sound_volume=0.3)
```

### 4.3 Личные сообщения

| Метод | Что делает |
|---|---|
| `lc.dm_list()` | Список твоих ЛС-чатов |
| `lc.dm_open(nick)` | Открыть/создать ЛС по нику → `{chat_id, peer, ...}` |

```python
chat = lc.dm_open("mardaster23bot")   # ник без @, регистр не важен
print(chat["chat_id"])                # dm:bot_...:u-...
```

### 4.4 Серверы, каналы, роли

| Метод | Что делает |
|---|---|
| `lc.workspace()` | Твои серверы (+ у каждого `channels`) |
| `lc.server_members(server_id)` | Участники сервера |
| `lc.server_roles(server_id)` | Роли сервера |
| `lc.server_channels(server_id)` | Каналы (из workspace) |
| `lc.server_leave(server_id)` | Выйти с сервера ⚠️ |
| `lc.server_update(server_id, name=..., description=...)` | Настройки сервера (нужны права) |
| `lc.channel_create(server_id, name, kind="Text", category_id=None)` | Создать канал |
| `lc.channel_update(server_id, channel_id, topic=..., ...)` | Изменить канал |
| `lc.channel_delete(server_id, channel_id)` | Удалить канал ⚠️ |
| `lc.role_upsert(server_id, ...)` | Создать/изменить роль |
| `lc.role_delete(server_id, role_id)` | Удалить роль ⚠️ |
| `lc.member_roles(server_id, user_id, roles)` | Выдать роли участнику |

```python
servers = lc.workspace()
main = servers[0]
for ch in main["channels"]:
    print(ch["channel_id"], ch["kind"], ch["name"])
```

### 4.5 Комнаты: прочтения и интеракции

| Метод | Что делает |
|---|---|
| `lc.room_read(room_id, seq)` | Отметить прочитанным до seq |
| `lc.room_reactions_toggle(room_id, seq, emoji)` | Поставить/снять реакцию |
| `lc.room_pins_toggle(room_id, seq)` | Закрепить/открепить сообщение |
| `lc.room_polls_vote(room_id, poll_id, options)` | Голосовать в опросе |
| `lc.room_commands(room_id)` | Список slash-команд комнаты |
| `lc.room_interactions(room_id, ...)` | Прочие интеракции |

> `seq` — номер сообщения в комнате (виден в WS-событиях/клиенте), не глобальный ID.

### 4.6 Активности, стикеры, медиа

| Метод | Что делает |
|---|---|
| `lc.activities_catalog()` | Каталог совместимых активностей (listen, draw…) |
| `lc.activity_room(room_id)` | Активность в комнате сейчас |
| `lc.activity_start(channel_id, kind, game_id, title)` | Запустить активность |
| `lc.activity_stop(channel_id)` | Остановить |
| `lc.sticker_packs_list()` | Установленные стикерпаки |
| `lc.sticker_pack_add/install/remove/uninstall(pack_id)` | Управление паками |
| `lc.media_presign_put(object_key)` | URL для загрузки файла |
| `lc.media_presign_get(object_key)` | URL для скачивания файла |
| `lc.avatar_url(file_id)` | Ссылка на аватар |

---

## 5. Сообщения: чтение, отправка, правка, удаление (от своего лица)

Работает через WebSocket `/ws` с тем же lc.wasm — реализовано в `realtime.mjs` (Node), клиент даёт простые методы:

```python
lc = LightComm()
lc.login()

# отправить в канал/ЛС от своего лица → ack с server_seq
ack = lc.send_message("general", "Привет из API!")
print(ack)                      # {'type':'ack', 'client_msg_id':..., 'server_seq': 361}

seq = ack["server_seq"]
lc.edit_message("general", seq, "Привет (исправлено)")   # правка
lc.delete_message("general", seq)                        # удаление

# история комнаты
msgs = lc.fetch_messages("general", after_seq=0, limit=50)
for m in msgs:
    print(m["server_seq"], m["sender_id"], m["text"])

# ЛС
chat = lc.dm_open("mardaster23bot")
lc.send_message(chat["chat_id"], "личное сообщение")

# live-события (deliver, presence, typing...) N миллисекунд
for ev in lc.listen(15000):
    print(ev)
```

`listen` ловит в том числе `deliver` — новые сообщения в реальном времени. Для длительного мониторинга запускай `node lightcomm/realtime.mjs <seedHex> <uid> <cookie> listen 0` и читай JSON-строки из stdout.

### Отправка сообщений ботом (Bot API)

Альтернатива от имени бота — HTTP, без WS:

```python
import urllib.request, json

BOT_TOKEN = "lcbot_<id>:<secret>"  # токен от @botfather
BASE = "https://chat.bvnet.org/bot/" + BOT_TOKEN

def bot_call(method, **params):
    req = urllib.request.Request(
        f"{BASE}/{method}",
        data=json.dumps(params).encode(),
        headers={"Content-Type": "application/json"},
    )
    return json.loads(urllib.request.urlopen(req, timeout=15).read())

print(bot_call("getMe"))
print(bot_call("sendMessage", room_id="<room_id>", text="привет"))
```

Известные методы: `getMe`, `getMyCommands`, `getChat` (нужен `room_id`), `sendMessage`, `getUpdates`. Создание ботов — через @botfather внутри LightComm (он виден в `dm_list`).

---

## 6. Голос: прослушивание в реальном времени

Готовая программа для тестов с другом:

```bash
cd /home/Projects/LightComm

# список голосовых каналов
python3 -m lightcomm.listen --list

# слушать канал (звук играет через колонки/наушники)
python3 -m lightcomm.listen main_tetst_1797938151605

# слушать + писать запись в WAV
python3 -m lightcomm.listen main_tetst_1797938151605 --record zapis.wav
```

Остановка — Ctrl+C (корректно покидает канал). Как работает:

1. Вход по seed → WS `/ws` → `voice_join` (WASM) → сервер даёт `voice_ticket` (SFU-нода + токен)
2. Подключение к `wss://chat.bvnet.org/sfu?token=...` (node-datachannel/libdatachannel)
3. RecvOnly Opus-трек → offer/answer → ICE через `turn.bvnet.org` → RTP
4. Opus-декод (`@discordjs/opus`) → PCM 48 kHz stereo → `aplay`/`paplay` (+ WAV-запись)

Низкоуровневые методы клиента:

```python
lc.voice_join(channel_id, hold_ms=15000)  # короткая сессия: статус, bytes_received
lc.voice_leave(channel_id)
proc = lc.voice_listen(channel_id, record="zapis.wav")  # фоновый слушатель
lc.voice_stop(proc)                        # корректный выход
```

⚠️ Звук слышен только когда в канале **кто-то говорит** (SFU не транслирует тишину) — `bytes_received: 0` при пустом канале это норма. Для передачи своего микрофона нужен аудиовход: в `voice-listen.mjs` трек RecvOnly; отправку можно добавить через `Audio(mid, 'SendOnly')` + capture с микрофона.

## 7. Траблшутинг

| Ошибка | Причина / решение |
|---|---|
| `invalid_json: Некорректный JSON-запрос` | Не хватает обязательного поля тела (например, `signature` или `target_nick`). Сверь тело с разделом 7 |
| `Malformed signature` | Подпись не base64/не 64 байта — проверь signer.mjs и seed |
| `bad_signature: Invalid digital signature` | Формат payload не совпал или seed не тот. Проверь формат (раздел 7) и время системы (`date +%s%3N` должно быть UTC-ms) |
| `http_404` / `asset not found` | Не тот путь или метод отсутствует на этом сервере |
| `node: not found` | Node.js нужен для подписей: `nvm install node` или установи пакет |
| Сессия протухла | Удали `.session.json` или вызови `lc.login(force=True)` |
| Сменил ключ восстановления на сайте | Старый `seed.bin` больше не действителен — извлеки заново из браузера |

Диагностика signer вручную:

```bash
SEED=$(xxd -p -c64 lightcomm/seed.bin)
node lightcomm/signer.mjs "$SEED" "login:1735000000000"
# → {"pubkey_b64":"...","sig_b64":"..."}
# pubkey должен быть: aLFLA2ZLj40dknhqTeL4uqE2cHQZVE5LWAekPg0q3rI= (для этого seed)
```

---

## 8. Справочник форматов подписи

Восстановлены из официального web-клиента (`app.js`, функция `Ud`) — `<ts>` добавляется **последней** частью, всегда в миллисекундах:

```
# без user_id
login:<ts>

# <uid>:<ts>
workspace        update_profile     dm_list         sp_list
qr_create        resolve            users_get

# <uid>:<X>:<ts>
dm_open:<uid>:<nick>              members:<server_id>:<uid>
roles_list:<server_id>:<uid>      ch_create:<server_id>:<uid>
srv_update:<server_id>:<uid>      leave:<server_id>:<uid>
role_upsert:<server_id>:<uid>     role_delete:<server_id>:<uid>
member_roles:<server_id>:<uid>    activity_start:<uid>:<channel_id>
activity_stop:<uid>:<channel_id>

# <uid>:<X>:<Y>:<ts>
sess_list:<uid>:<sid>                          sess_revoke_others:<uid>:<sid>
sess_revoke:<uid>:<sid>:<target_sid>
ch_update:<server_id>:<channel_id>:<uid>       ch_delete:<server_id>:<channel_id>:<uid>
room_read:<uid>:<room_id>:<seq>                pin:<uid>:<room_id>:<seq>
poll_vote:<uid>:<room_id>:<poll_id>            media_put:<uid>:<object_key>
media_get:<uid>:<object_key>

# <uid>:<X>:<Y>:<Z>:<ts>
react:<uid>:<room_id>:<seq>:<emoji>

# чеклисты (клауды)
cl_add / cl_cfg / cl_toggle:<room>:<item>:<...>
```

Где: `uid` — твой user_id, `sid` — session_id клиента, `ts` — `Date.now()`.

---

## 9. Ограничения и безопасность

- **Realtime реализован** (`realtime.mjs` + методы `send_message` / `edit_message` / `delete_message` / `fetch_messages` / `listen`). Каждый вызов открывает короткоживущую WS-сессию: для постоянного мониторинга держи процесс `listen` или увеличь таймауты.
- **E2EE-комнаты**: содержимое защищённых комнат не расшифровывается без ключа комнаты epoch'а; обычные комнаты работают полностью.
- **Rate limits**: подпись занимает ~100 мс (Node spawn). Для массовых вызовов держи один `LightComm` и, при необходимости, перепиши `signer.mjs` в режим демона.
- **Часовой пояс**: подпись живёт минуты — время машины должно быть точным (NTP).
- **seed.bin**: держи в `chmod 600`, не в git. Уже добавлен в `.gitignore`:
  ```
  lightcomm/seed.bin
  lightcomm/.session.json
  ```
- Клиент имитирует настоящий web-клиент на уровне подписей, но сервер логирует IP/UA — использовать в рамках своих аккаунтов и правил сервиса.
