# lightcomm-api

<p align="center">
  <a href="#установка"><img alt="Python" src="https://img.shields.io/badge/python-3.10%2B-blue"></a>
  <a href="#установка"><img alt="Deps" src="https://img.shields.io/badge/dependencies-0-success"></a>
  <a href="LICENSE"><img alt="License" src="https://img.shields.io/badge/license-MIT-green"></a>
</p>

> Неофициальная Python-библиотека для [LightComm](https://chat.bvnet.org) — самописного чата с E2EE, голосовыми каналами и ботами.

Полный программный доступ к аккаунту **от своего лица**: профиль, сессии, ЛС, серверы/каналы/роли, realtime-сообщения (чтение/отправка/правка/удаление), голосовые каналы, интеракции, стикеры, медиа и Bot API.

## Установка

```bash
pip install git+https://github.com/Mardaster/LightComm.git

# с поддержкой SOCKS-прокси (HTTP-прокси работают и без этого):
pip install "git+https://github.com/Mardaster/LightComm.git#egg=lightcomm-api[socks]"
```

или из клона:

```bash
git clone https://github.com/Mardaster/LightComm
cd LightComm
pip install .
```

Требования: **Python 3.10+** — REST-авторизация и все запросы работают без внешних зависимостей и без Node.js (подписи Ed25519 считаются чистым Python'ом). Node.js нужен только для realtime-сообщений/голоса (WASM-обфускация фреймов сайта). Для SOCKS-прокси дополнительно: `pip install "lightcomm-api[socks]"`.

## Авторизация

Аккаунт LightComm — это не логин+пароль, а **32-байтовый ключ восстановления** (Ed25519 seed). Библиотека умеет сама извлекать его из браузера и логиниться:

```bash
# найти seed во всех браузерах, проверить, сохранить в seed.bin и войти
python3 -m lightcomm.auth

# только извлечь ключ (не входить)
python3 -m lightcomm.auth --save-only

# ввести ключ вручную (hex 64 символа или base64)
python3 -m lightcomm.auth --manual

# через прокси (HTTP или SOCKS)
python3 -m lightcomm.auth --proxy http://127.0.0.1:8080
python3 -m lightcomm.auth --proxy socks5://user:pass@host:1080

# искать только в конкретном браузере
python3 -m lightcomm.auth --browser chrome
```

Поддерживаемые браузеры: **Firefox, Chrome, Chromium, Edge, Brave, Opera, Vivaldi, Yandex Browser, LibreWolf, Waterfox, Zen** (Windows, Linux, macOS). Правильность seed проверяется криптографически: userId (первые 6 байт seed) и DH-ключ сверяются с данными сайта — ложные кандидаты отсекаются автоматически.

## Быстрый старт

```python
from lightcomm.client import LightComm

lc = LightComm()          # читает lightcomm/seed.bin
me = lc.login()           # Ed25519-подпись login:<ts> -> cookie + профиль

# Сообщения от своего лица (WebSocket + WASM-обфускация)
ack = lc.send_message("general", "Привет из API!")   # {'server_seq': 361, ...}
lc.edit_message("general", ack["server_seq"], "Поправил")
lc.delete_message("general", ack["server_seq"])
lc.fetch_messages("general", limit=20)               # история

# ЛС
chat = lc.dm_open("friend_nick")
lc.send_message(chat["chat_id"], "личное сообщение")

# Live-события (новые сообщения, typing, presence)
for ev in lc.listen(15000):
    print(ev)

# Профиль (все поля: ник-цвета, шрифты, CSS, аватары/баннеры)
lc.update_profile(bio="привет из API", nick_color="#ff79c6")

# Сессии (устройства, IP, отзыв)
lc.sessions_list()
lc.sessions_revoke("<session_id>")

# Серверы, каналы, роли, реакции, пины, голосования, чеклисты, стикеры, медиа
lc.workspace(); lc.server_members("main"); lc.room_reactions_toggle(...)
```

Прокси:

```python
lc = LightComm(proxy="socks5://user:pass@host:1080")   # или env LIGHTCOMM_PROXY
```

### Голосовые каналы

```bash
# слушать голосовой канал (звук в колонки + запись в WAV)
python3 -m lightcomm.listen <channel_id> --record zapis.wav
python3 -m lightcomm.listen --list          # список голосовых каналов
```

```python
proc = lc.voice_listen(channel_id, record="zapis.wav")  # фоновый слушатель
lc.voice_stop(proc)                                      # корректный выход
lc.voice_join(channel_id, hold_ms=15000)                 # статус без воспроизведения
```

Пайплайн: WS `voice_join` (WASM) → ticket → WebRTC до SFU → opus 48 kHz → aplay/paplay + WAV.

### CLI

```bash
python3 -m lightcomm.client                 # логин + профиль
python3 -m lightcomm.client dm_list         # любой метод как CLI
python3 -m lightcomm.listen --list          # голосовые каналы
```

## Как это работает

1. **Вход**: `login:<ts>` → `POST /api/login` → httpOnly-cookie на 30 дней
2. **Запросы**: каждый мутирующий вызов несёт `user_id + timestamp_ms + Ed25519-подпись` (справочник форматов — [INSTRUCTIONS.md](lightcomm/INSTRUCTIONS.md))
3. **Подписи** — Ed25519 считаются чистым Python'ом (Node/lc.wasm опциональны: `LC_USE_NODE=1`)
4. **Realtime** — WebSocket `/ws` с WASM-обфускацией фреймов (`realtime.mjs`)
5. **Голос** — `voice_join` → ticket → WebRTC до SFU (str0m), opus 48 kHz (`voice-listen.mjs`)

## Структура

```
lightcomm/
├── client.py          # основной клиент (REST + realtime + voice control)
├── auth.py            # авторизация: браузеры, прокси, интерактивный вход
├── listen.py          # CLI прослушивания голосовых каналов
├── signer.mjs         # Ed25519-подписант (Node + lc.wasm)
├── realtime.mjs       # WS-клиент: сообщения, presence, voice signaling
├── voice.mjs          # голос: join/leave/status
├── voice-listen.mjs   # голос: приём аудио в реальном времени + WAV
├── lc.wasm            # криптоядро сайта (скачивается с chat.bvnet.org)
├── seed.bin           # ВАШ ключ восстановления (не коммитится!)
└── findings/          # реверс-инженерия протокола (5 отчётов)
```

## Документация

- [lightcomm/INSTRUCTIONS.md](lightcomm/INSTRUCTIONS.md) — полная инструкция: все методы, форматы подписей, траблшутинг, безопасность
- [lightcomm/findings/](lightcomm/findings/) — реверс-инженерия: [Bot API](lightcomm/findings/bot-api.md), [сообщения и комнаты](lightcomm/findings/messages-rooms.md), [медиа](lightcomm/findings/media.md), [голос/SFU](lightcomm/findings/voice-sfu.md), [авторизация и E2EE](lightcomm/findings/auth-e2ee-misc.md)

## Ограничения

- Отправка микрофона в голос не реализована (приём работает); протокол описан в findings/voice-sfu.md
- E2EE-комнаты: расшифровка контента требует epoch-ключей (контур описан, не автоматизирован)
- Один WS-процесс = один голосовой канал

## Безопасность

`seed.bin` = **полный доступ к аккаунту** (эквивалент логина+пароля). Библиотека хранит его с правами `600` и исключает из git; никому не передавайте его. Используйте только со своими аккаунтами и в рамках правил сервиса.

## Disclaimer

Неофициальный клиент, не связан с разработчиками LightComm.

MIT License
