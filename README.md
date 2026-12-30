# lightcomm-api

> Неофициальная Python-библиотека для [LightComm](https://chat.bvnet.org) — самописного чата с E2EE, голосовыми каналами и ботами.

Полный программный доступ к аккаунту **от своего лица**: профиль, сессии, ЛС, серверы/каналы/роли, realtime-сообщения (чтение/отправка/правка/удаление), голосовые каналы (прослушивание), интеракции, стикеры, медиа и Bot API.

```bash
pip install .
```

## Возможности

| Блок | Что умеет |
|---|---|
| **Аккаунт** | Вход по ключу восстановления (Ed25519), профиль (все поля: ник-цвета, шрифты, CSS, аватары/баннеры), сессии (список/отзыв) |
| **Сообщения** | Отправка/правка/удаление от своего лица через WebSocket, история комнат, live-события (deliver, typing, presence) |
| **ЛС** | Список чатов, открытие ЛС по нику |
| **Серверы** | Workspace, участники, каналы, роли, выдача ролей, создание/удаление каналов |
| **Интеракции** | Реакции, пины, голосования, прочтения, чеклисты, slash-команды |
| **Голос** | Подключение к SFU (WebRTC), прослушивание голосовых каналов в реальном времени + WAV-запись |
| **Медиа** | Presign PUT/GET, AES-256-GCM шифрование, аватары, стикеры |
| **Боты** | Полный Bot API (31 метод): сообщения, медиа, опросы, чеклисты, стикерпаки |

## Быстрый старт

```python
from lightcomm.client import LightComm

lc = LightComm()          # читает lightcomm/seed.bin (32 байта ключа восстановления)
me = lc.login()           # Ed25519-подпись login:<ts> -> cookie + профиль

# Профиль
lc.update_profile(bio="привет из API", nick_color="#ff79c6")

# Сообщения от своего лица (WebSocket + WASM-обфускация)
ack = lc.send_message("general", "Привет из API!")   # {'server_seq': 361, ...}
lc.edit_message("general", ack["server_seq"], "Поправил")
lc.fetch_messages("general", limit=20)               # история

# ЛС
chat = lc.dm_open("friend_nick")
lc.send_message(chat["chat_id"], "личное сообщение")

# Live-события
for ev in lc.listen(15000):
    print(ev)
```

### Голосовые каналы

```bash
# слушать голосовой канал (звук в колонки + запись в WAV)
python3 -m lightcomm.listen main_tetst_1797938151605 --record zapis.wav
```

```python
proc = lc.voice_listen(channel_id, record="zapis.wav")  # фоновый слушатель
lc.voice_stop(proc)                                      # корректный выход
```

### CLI

```bash
python3 -m lightcomm.client                 # логин + профиль
python3 -m lightcomm.client workspace       # любые методы как CLI
python3 -m lightcomm.listen --list          # голосовые каналы
```

## Как это работает

LightComm не использует пароли: аккаунт = Ed25519-ключ (32 байта seed). Библиотека подписывает каждый запрос той же схемой, что официальный веб-клиент:

1. **Вход**: `login:<ts>` → `POST /api/login` → httpOnly-cookie на 30 дней
2. **Запросы**: каждый мутирующий вызов несёт `user_id + timestamp_ms + signature` (справочник форматов — в [INSTRUCTIONS.md](lightcomm/INSTRUCTIONS.md))
3. **Подписи** — через оригинальный `lc.wasm` сайта в Node (`signer.mjs`)
4. **Realtime** — WebSocket `/ws` с WASM-обфускацией фреймов (`realtime.mjs`)
5. **Голос** — `voice_join` → ticket → WebRTC до SFU (str0m), opus 48 kHz (`voice-listen.mjs`)

Требования: Python 3.10+, Node.js. Python-зависимостей нет.

## Структура

```
lightcomm/
├── client.py          # основной клиент (REST + realtime + voice control)
├── listen.py          # CLI прослушивания голосовых каналов
├── signer.mjs         # Ed25519-подписант (Node + lc.wasm)
├── realtime.mjs       # WS-клиент: сообщения, presence, voice signaling
├── voice.mjs          # голос: join/leave/status
├── voice-listen.mjs   # голос: приём аудио в реальном времени + WAV
├── lc.wasm            # криптоядро сайта (скачивается с chat.bvnet.org)
├── seed.bin           # ВАШ ключ восстановления (не коммитится!)
└── findings/          # реверс-инженерия протокола (5 отчётов)
```

## Получение seed

Seed — это ваш ключ восстановления из веб-клиента (32 байта). Он хранится в браузере: Firefox IndexedDB → `lightcomm_v1` → store `keys` → запись `identity`. Положите его в `lightcomm/seed.bin`:

```bash
xxd -r -p seed.hex > lightcomm/seed.bin && chmod 600 lightcomm/seed.bin
```

Проверка: `lc_dh_pubkey(seed)` из WASM должен совпасть с `lc_e2ee_id_pub_v2` из localStorage сайта.

## Документация

- [INSTRUCTIONS.md](lightcomm/INSTRUCTIONS.md) — полная инструкция: все методы, форматы подписей, траблшутинг, безопасность
- [findings/](lightcomm/findings/) — 5 отчётов реверс-инженерии (Bot API, сообщения, медиа, голос/SFU, авторизация/E2EE)

## Ограничения

- Отправка микрофона в голос не реализована (приём работает); протокол описан в findings/voice-sfu.md
- E2EE-комнаты: расшифровка контента требует epoch-ключей (контур описан, не автоматизирован)
- Seed = полный доступ к аккаунту. Храните `seed.bin` в секрете (`chmod 600`), он в `.gitignore`

## Disclaimer

Неофициальный клиент, не связан с разработчиками LightComm. Используйте только со своими аккаунтами и в рамках правил сервиса.

MIT License
