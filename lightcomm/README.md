# LightComm User API Client

Неофициальный клиент user-API **chat.bvnet.org**. Даёт полный программный контроль над своим аккаунтом: профиль, сессии, ЛС, серверы/каналы/роли, реакции/пины/голосования, активности, стикеры, медиа-пресайнинг.

## Как это работает

1. **Вход** — сайт использует ключ восстановления (32 байта, Ed25519 seed identity). Протокол входа: подписать payload `login:<timestamp_ms>`, отправить `POST /api/login {pubkey_ed25519, timestamp_ms, signature}` — сервер возвращает профиль и ставит httpOnly-cookie `lc_app_gate` (30 дней).
2. **Подпись запросов** — каждый мутирующий/личный запрос требует `user_id`, `timestamp_ms` и Ed25519-подпись payload'а определённого формата. Подписи делаются site WASM (`lc.wasm`) через Node (`signer.mjs`) — той же библиотекой, что и в браузере.
3. **Cookie** кэшируется в `.session.json`, повторный логин не нужен.

> Seed извлечён из IndexedDB профиля Firefox (`keys → identity → seed`) и подтверждён криптографически: DH-публичный ключ из WASM совпал с `lc_e2ee_id_pub_v2` из localStorage. Храните `seed.bin` в секрете — это полный доступ к аккаунту.

## Установка

- Node.js рядом с клиентом; Python 3.10+ без внешних зависимостей.
- Файлы: `client.py`, `signer.mjs`, `lc.wasm`, `seed.bin`.

## Использование

```python
from lightcomm.client import LightComm

lc = LightComm()
me = lc.login()                       # профиль + cookie

# Профиль
lc.update_profile(bio="новый био", nick_color="#ff79c6", display_name="Mardaster")

# Сессии (показ/отзыв)
print(lc.sessions_list())
lc.sessions_revoke("<session_id>")
lc.sessions_revoke_others()

# ЛС
print(lc.dm_list())
print(lc.dm_open("mardaster23bot"))

# Серверы
print(lc.workspace())                  # серверы + каналы
print(lc.server_members("main"))
print(lc.server_roles("main"))
lc.server_channels("main")             # из workspace

# Интеракции
lc.room_reactions_toggle("<room_id>", seq=120, emoji="👍")
lc.room_pins_toggle("<room_id>", seq=120)
lc.room_read("<room_id>", seq=120)

# Медиа
url = lc.media_presign_get("<object_key>")["url"]
```

CLI:

```bash
python -m lightcomm.client                 # login + профиль
python -m lightcomm.client dm_list
python -m lightcomm.client workspace
```

## Форматы подписи (восстановлены из web-клиента)

```
login:<ts>                                  workspace:<uid>:<ts>
update_profile:<uid>:<ts>                   dm_list:<uid>:<ts>
dm_open:<uid>:<nick>:<ts>                   sp_list:<uid>:<ts>
sess_list:<uid>:<sid>:<ts>                  qr_create:<uid>:<ts>
sess_revoke:<uid>:<sid>:<target>:<ts>       sess_revoke_others:<uid>:<sid>:<ts>
members/roles_list/leave/srv_update:<server_id>:<uid>:<ts>
ch_create:<server_id>:<uid>:<ts>            ch_update/delete:<server_id>:<channel_id>:<uid>:<ts>
member_roles/role_upsert:<server_id>:<uid>:<ts>
room_read:<uid>:<room_id>:<seq>:<ts>        react:<uid>:<room_id>:<seq>:<emoji>:<ts>
pin:<uid>:<room_id>:<seq>:<ts>              poll_vote:<uid>:<room_id>:<poll_id>:<ts>
media_put/media_get:<uid>:<object_key>:<ts> activity_start/stop:<uid>:<channel_id>:<ts>
```

## Ограничения

- **Realtime (WebSocket `/ws`) не реализован**: трафик зашифрован end-to-end (WASM, epoch-ключи комнат). Отправка сообщений в комнаты идёт только через WS — используйте Bot API (`/bot/<token>/sendMessage`) или веб-клиент. REST-часть (профиль/сессии/ЛС/серверы) покрывает всё управление пользователем.
- Медиа-загрузка: presign-URL получен, сам PUT на S3 нужно делать отдельно.
- Смена seed/выход из аккаунта на сайте инвалидирует `seed.bin`.
