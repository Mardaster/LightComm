"""LightComm user API client (chat.bvnet.org).

Полный программный доступ к аккаунту: профиль, сессии, ЛС, серверы/каналы/роли,
активности, стикеры, медиа. Каждый мутирующий/личный запрос подписывается
Ed25519-ключом identity — так же, как официальный веб-клиент.

Требования:
- Node.js (подписи через site WASM: signer.mjs + lc.wasm рядом с client.py)
- seed.bin — 32 байта ключа восстановления (identity seed)

Использование:

    from lightcomm.client import LightComm
    lc = LightComm()
    me = lc.login()                      # вход + полный профиль
    lc.update_profile(bio="hello")
    lc.dm_open("friend", "привет!")      # ник + первое сообщение (через WS-клиента)

Форматы подписи восстановлены из официального веб-клиента (app.js):
  login:<ts>
  workspace / update_profile / dm_list / sp_list / qr_create: <uid>:<ts>
  dm_open:<uid>:<nick>:<ts>
  sess_list:<uid>:<sid>:<ts>
  sess_revoke:<uid>:<sid>:<target_sid>:<ts>
  sess_revoke_others:<uid>:<sid>:<ts>
  members / roles_list / ch_create / srv_update / leave / member_roles:
      <server_id>:<uid>:<ts>
  ch_update / ch_delete: <server_id>:<channel_id>:<uid>:<ts>
  room_read:<uid>:<room_id>:<seq>:<ts>
  react:<uid>:<room_id>:<seq>:<emoji>:<ts>
  pin:<uid>:<room_id>:<seq>:<ts>
  poll_vote:<uid>:<room_id>:<poll_id>:<ts>
  media_put / media_get:<uid>:<object_key>:<ts>
  activity_start / activity_stop:<uid>:<channel_id>:<ts>
"""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

BASE = "https://chat.bvnet.org"
HERE = Path(__file__).resolve().parent


class LightCommError(RuntimeError):
    """Ошибка API: код, сообщение, HTTP-статус и detail (если сервер дал)."""

    def __init__(self, code: str, message: str, status: int, detail: Any = None):
        super().__init__(f"{code}: {message} (HTTP {status})")
        self.code = code
        self.message = message
        self.status = status
        self.detail = detail


def _find_seed_file() -> Path | None:
    """Поиск seed.bin: cwd → ~/.lightcomm → каталог пакета (для pip-установок)."""
    for d in (Path.cwd(), Path.home() / ".lightcomm", HERE):
        f = d / "seed.bin"
        if f.is_file() and f.stat().st_size == 32:
            return f
    return None


def _data_dir() -> Path:
    """Каталог пользовательских данных: cwd → ~/.lightcomm (site-packages read-only)."""
    env = os.environ.get("LIGHTCOMM_HOME")
    if env:
        d = Path(env)
    elif (Path.cwd() / "seed.bin").is_file():
        d = Path.cwd()
    else:
        d = Path.home() / ".lightcomm"
    d.mkdir(parents=True, exist_ok=True)
    return d


class LightComm:
    def __init__(
        self,
        seed: bytes | None = None,
        *,
        base: str = BASE,
        session_file: str | Path | None = None,
        proxy: str | None = None,
    ) -> None:
        """seed: 32 байта ключа восстановления, иначе ищется seed.bin
        (cwd → ~/.lightcomm → каталог пакета).
        session_file: кэш cookie/профиля (по умолчанию ~/.lightcomm/.session.json).
        proxy: http://host:port или socks5://user:pass@host:port
        (иначе env LIGHTCOMM_PROXY / HTTPS_PROXY)."""
        self.base = base.rstrip("/")
        if seed is None:
            seed_file = _find_seed_file()
            if seed_file is None:
                raise FileNotFoundError(
                    "seed.bin не найден (ищем в ., ~/.lightcomm, каталоге пакета). "
                    "Запустите: python3 -m lightcomm.auth"
                )
            seed = seed_file.read_bytes()
        if len(seed) != 32:
            raise ValueError(f"seed must be 32 bytes, got {len(seed)}")
        self.seed = seed
        self.session_file = Path(session_file or _data_dir() / ".session.json")
        self.proxy = proxy or os.environ.get("LIGHTCOMM_PROXY") or os.environ.get("HTTPS_PROXY") or None
        self.cookie: str | None = None
        self.user: dict[str, Any] | None = None
        self._extra: dict[str, Any] = {}
        self._listeners: list[tuple[str, subprocess.Popen]] = []
        self._load_session()

    # ---------------- низкий уровень ----------------

    def _opener(self):
        """Opener с учётом прокси (http/https напрямую, socks через PySocks)."""
        if not self.proxy:
            return urllib.request.build_opener()
        if self.proxy.startswith("socks"):
            try:
                import socks  # type: ignore
                from sockshandler import SocksiPyHandler  # type: ignore
            except ImportError:
                raise SystemExit("Для SOCKS-прокси: pip install pysocks")
            m = re.match(r"(socks[45h]?)://(?:([^:]+):([^@]+)@)?([^:]+):(\d+)", self.proxy)
            if not m:
                raise ValueError(f"Не удалось разобрать SOCKS-прокси: {self.proxy}")
            scheme, user, pwd, host, port = m.groups()
            st = {"socks": 5, "socks5": 5, "socks5h": 5, "socks4": 4}[scheme]
            return urllib.request.build_opener(
                SocksiPyHandler(st, host, int(port), username=user, password=pwd)
            )
        return urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": self.proxy, "https": self.proxy})
        )

    def _sign(self, payload: str) -> tuple[str, str]:
        """(pubkey_b64, sig_b64) для payload.

        По умолчанию — чистый Python (ed25519.py, без Node и без зависимостей).
        Node/lc.wasm не нужен для REST: подписи Ed25519 идентичны сайтным.
        LC_USE_NODE=1 — форсировать подпись через WASM сайта.
        """
        if not os.environ.get("LC_USE_NODE"):
            from .ed25519 import publickey, sign

            ts = payload.rsplit(":", 1)[-1]
            sig = sign(self.seed, payload.encode())
            pub = publickey(self.seed)
            return (
                base64.b64encode(pub).decode(),
                base64.b64encode(sig).decode(),
            )
        proc = subprocess.run(
            ["node", str(HERE / "signer.mjs"), self.seed.hex(), payload],
            capture_output=True,
            text=True,
            check=True,
        )
        d = json.loads(proc.stdout)
        return d["pubkey_b64"], d["sig_b64"]

    def _signed_body(self, payload_parts: list[str], **extra: Any) -> dict[str, Any]:
        """Тело: user_id + timestamp_ms + signature. В payload_parts НЕ входит ts —
        он добавляется последней частью автоматически."""
        uid = self.user["user_id"] if self.user else "u-login"
        ts = int(time.time() * 1000)
        payload = ":".join([*payload_parts, str(ts)])
        _, sig = self._sign(payload)
        return {"user_id": uid, "timestamp_ms": ts, "signature": sig, **extra}

    def _request(
        self,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        method: str | None = None,
    ) -> Any:
        url = self.base + path
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Content-Type": "application/json", "User-Agent": "LightCommClient/1.0"}
        if self.cookie:
            headers["Cookie"] = self.cookie
        req = urllib.request.Request(
            url, data=data, headers=headers, method=method or ("POST" if data else "GET")
        )
        try:
            resp = self._opener().open(req, timeout=30)
        except urllib.error.HTTPError as e:
            raw = e.read().decode(errors="replace")
            try:
                err = json.loads(raw)
            except ValueError:
                err = {"error": f"http_{e.code}", "message": raw[:200]}
            raise LightCommError(
                err.get("error", f"http_{e.code}"),
                err.get("message", ""),
                e.code,
                err.get("detail"),
            ) from None
        set_cookie = resp.headers.get("Set-Cookie")
        if set_cookie:
            self.cookie = set_cookie.split(";", 1)[0]
            self._save_session()
        raw = resp.read().decode(errors="replace")
        return json.loads(raw) if raw else None

    def _load_session(self) -> None:
        if self.session_file.exists():
            try:
                d = json.loads(self.session_file.read_text())
                self.cookie = d.get("cookie")
                self.user = d.get("user")
                self._extra = d.get("extra") or {}
            except ValueError:
                pass

    def _save_session(self) -> None:
        self.session_file.write_text(
            json.dumps({"cookie": self.cookie, "user": self.user, "extra": self._extra})
        )

    def _post(self, payload_parts: list[str], path: str, **extra: Any) -> Any:
        return self._request(path, self._signed_body(payload_parts, **extra))

    @staticmethod
    def _q(value: str) -> str:
        return urllib.parse.quote(str(value), safe="")

    # ---------------- вход / сессии ----------------

    def login(self, force: bool = False) -> dict[str, Any]:
        """Вход по ключу восстановления (payload `login:<ts>`).
        Кэширует cookie и профиль в session_file."""
        if self.user and self.cookie and not force:
            return self.user
        ts = int(time.time() * 1000)
        pubkey, sig = self._sign(f"login:{ts}")
        self.user = self._request(
            "/api/login",
            {"pubkey_ed25519": pubkey, "timestamp_ms": ts, "signature": sig},
        )
        self._save_session()
        return self.user

    me = login

    def sessions_list(self) -> list[dict[str, Any]]:
        uid = self.uid
        sid = self.own_session_id
        r = self._post(["sess_list", uid, sid], "/api/sessions/list", session_id=sid)
        return r if isinstance(r, list) else (r or {}).get("sessions", [])

    def sessions_revoke(self, target_session_id: str) -> dict[str, Any]:
        uid, sid = self.uid, self.own_session_id
        return self._post(
            ["sess_revoke", uid, sid, target_session_id],
            "/api/sessions/revoke",
            session_id=sid,
            target_session_id=target_session_id,
        )

    def sessions_revoke_others(self) -> dict[str, Any]:
        uid, sid = self.uid, self.own_session_id
        return self._post(
            ["sess_revoke_others", uid, sid],
            "/api/sessions/revoke-others",
            session_id=sid,
        )

    @property
    def uid(self) -> str:
        if not self.user:
            self.login()
        return self.user["user_id"]

    @property
    def own_session_id(self) -> str:
        """session_id этого клиента (постоянный). Сервер показывает его в списке сессий."""
        sid = self._extra.get("session_id")
        if not sid:
            import uuid

            sid = uuid.uuid4().hex
            self._extra["session_id"] = sid
            self._save_session()
        return sid

    # ---------------- профиль ----------------

    def update_profile(self, **fields: Any) -> dict[str, Any]:
        """Любые поля профиля: display_name, bio, nick_color, nick_color2,
        nick_effect, nick_font, nick_custom_css, pronouns, thought,
        profile_bg, sound_pack, sound_volume, avatar_base64, banner_base64,
        member_banner_base64, user_tag_icon_base64 ..."""
        return self._post(["update_profile", self.uid], "/api/profile/update", **fields)

    def get_user(self, user_id: str) -> dict[str, Any] | None:
        try:
            return self._request(f"/api/users/{self._q(user_id)}")
        except LightCommError as e:
            if e.status == 404:
                return None
            raise

    def resolve_users(self, user_ids: list[str]) -> dict[str, dict[str, Any]]:
        if not user_ids:
            return {}
        r = self._post(["resolve", self.uid], "/api/users/resolve", user_ids=user_ids)
        return (r or {}).get("users", {}) if isinstance(r, dict) else {}

    # ---------------- ЛС ----------------

    def dm_list(self) -> list[dict[str, Any]]:
        r = self._post(["dm_list", self.uid], "/api/dm/list")
        return (r or {}).get("chats", []) if isinstance(r, dict) else (r or [])

    def dm_open(self, target_nick: str) -> dict[str, Any]:
        """Открыть (или создать) ЛС с ником. payload: dm_open:<uid>:<nick>:<ts>"""
        nick = target_nick.lstrip("@").lower()
        return self._post(["dm_open", self.uid, nick], "/api/dm/open", target_nick=nick)

    # ---------------- серверы / каналы / роли ----------------

    def workspace(self) -> list[dict[str, Any]]:
        """Список серверов пользователя. payload: workspace:<uid>:<ts>"""
        r = self._post(["workspace", self.uid], "/api/workspace")
        return (r or {}).get("servers", []) if isinstance(r, dict) else (r or [])

    def server_members(self, server_id: str) -> list[dict[str, Any]]:
        r = self._post(
            ["members", server_id, self.uid],
            f"/api/servers/{self._q(server_id)}/members",
        )
        return (r or {}).get("members", []) if isinstance(r, dict) else (r or [])

    def server_roles(self, server_id: str) -> list[dict[str, Any]]:
        r = self._post(
            ["roles_list", server_id, self.uid],
            f"/api/servers/{self._q(server_id)}/roles",
        )
        return (r or {}).get("roles", []) if isinstance(r, dict) else (r or [])

    def server_channels(self, server_id: str) -> list[dict[str, Any]]:
        """Каналы берутся из объекта сервера в /api/workspace (отдельного
        list-эндпоинта нет; POST .../channels создаёт канал)."""
        for srv in self.workspace():
            if srv.get("server_id") == server_id:
                return srv.get("channels") or []
        return []

    def server_leave(self, server_id: str) -> dict[str, Any]:
        return self._post(["leave", server_id, self.uid], f"/api/servers/{self._q(server_id)}/leave")

    def server_update(self, server_id: str, **fields: Any) -> dict[str, Any]:
        return self._post(
            ["srv_update", server_id, self.uid],
            f"/api/servers/{self._q(server_id)}/update",
            **fields,
        )

    def channel_create(self, server_id: str, name: str, kind: str = "Text", **extra: Any) -> dict[str, Any]:
        return self._post(
            ["ch_create", server_id, self.uid],
            f"/api/servers/{self._q(server_id)}/channels",
            name=name,
            kind=kind,
            **extra,
        )

    def channel_update(self, server_id: str, channel_id: str, **fields: Any) -> dict[str, Any]:
        return self._post(
            ["ch_update", server_id, channel_id, self.uid],
            f"/api/servers/{self._q(server_id)}/channels/{self._q(channel_id)}/update",
            **fields,
        )

    def channel_delete(self, server_id: str, channel_id: str) -> dict[str, Any]:
        return self._post(
            ["ch_delete", server_id, channel_id, self.uid],
            f"/api/servers/{self._q(server_id)}/channels/{self._q(channel_id)}/delete",
        )

    def role_upsert(self, server_id: str, **fields: Any) -> dict[str, Any]:
        return self._post(
            ["role_upsert", server_id, self.uid],
            f"/api/servers/{self._q(server_id)}/roles/upsert",
            **fields,
        )

    def role_delete(self, server_id: str, role_id: str) -> dict[str, Any]:
        return self._post(
            ["role_delete", server_id, self.uid],
            f"/api/servers/{self._q(server_id)}/roles/delete",
            role_id=role_id,
        )

    def member_roles(self, server_id: str, target_user_id: str, roles: list[str]) -> dict[str, Any]:
        return self._post(
            ["member_roles", server_id, self.uid],
            f"/api/servers/{self._q(server_id)}/members/roles",
            target_user_id=target_user_id,
            roles=roles,
        )

    # ---------------- комнаты: чтение/интеракции ----------------

    def room_read(self, room_id: str, seq: int) -> dict[str, Any]:
        """Отметка о прочтении (seq последнего сообщения)."""
        return self._post(
            ["room_read", self.uid, room_id, str(int(seq))],
            f"/api/rooms/{self._q(room_id)}/read",
            seq=int(seq),
        )

    def room_reactions_toggle(self, room_id: str, seq: int, emoji: str) -> dict[str, Any]:
        return self._post(
            ["react", self.uid, room_id, str(int(seq)), emoji],
            f"/api/rooms/{self._q(room_id)}/reactions/toggle",
            seq=int(seq),
            emoji=emoji,
        )

    def room_pins_toggle(self, room_id: str, seq: int) -> dict[str, Any]:
        return self._post(
            ["pin", self.uid, room_id, str(int(seq))],
            f"/api/rooms/{self._q(room_id)}/pins/toggle",
            seq=int(seq),
        )

    def room_polls_vote(self, room_id: str, poll_id: str, options: list[int], multiple: bool = False) -> dict[str, Any]:
        return self._post(
            ["poll_vote", self.uid, room_id, str(poll_id)],
            f"/api/rooms/{self._q(room_id)}/polls/vote",
            poll_id=str(poll_id),
            options=options,
            multiple=multiple,
        )

    def room_commands(self, room_id: str) -> list[dict[str, Any]]:
        r = self._request(f"/api/rooms/{self._q(room_id)}/commands")
        return r.get("result", []) if isinstance(r, dict) else []

    def room_interactions(self, room_id: str) -> dict[str, Any]:
        """Текущие интеракции комнаты (реакции, пины, голоса, прочтения). GET без подписи."""
        return self._request(f"/api/rooms/{self._q(room_id)}/interactions")

    def checklist_add(self, room_id: str, item: str, **extra: Any) -> dict[str, Any]:
        """Добавить пункт чеклиста. payload: cl_add:<room>:...:<ts>"""
        return self._post(["cl_add", self.uid, room_id], f"/api/rooms/{self._q(room_id)}/checklists/add", item=item, **extra)

    def checklist_toggle(self, room_id: str, item_id: str, done: bool) -> dict[str, Any]:
        return self._post(["cl_toggle", self.uid, room_id, item_id], f"/api/rooms/{self._q(room_id)}/checklists/toggle", item_id=item_id, done=done)

    def checklist_settings(self, room_id: str, **fields: Any) -> dict[str, Any]:
        return self._post(["cl_cfg", self.uid, room_id], f"/api/rooms/{self._q(room_id)}/checklists/settings", **fields)

    # ---------------- активности ----------------

    def activities_catalog(self) -> list[dict[str, Any]]:
        r = self._request("/api/activities/catalog")
        return (r or {}).get("items", []) if isinstance(r, dict) else (r or [])

    def activity_room(self, room_id: str) -> dict[str, Any] | None:
        r = self._request(f"/api/activities/room/{self._q(room_id)}")
        return (r or {}).get("activity") if isinstance(r, dict) else None

    def activity_start(self, channel_id: str, kind: str, game_id: str, title: str | None = None) -> dict[str, Any]:
        return self._post(
            ["activity_start", self.uid, channel_id],
            "/api/activities/start",
            channel_id=channel_id,
            kind=kind,
            game_id=game_id,
            title=title,
        )

    def activity_stop(self, channel_id: str) -> dict[str, Any]:
        return self._post(["activity_stop", self.uid, channel_id], "/api/activities/stop", channel_id=channel_id)

    # ---------------- стикеры ----------------

    def sticker_packs_list(self) -> list[dict[str, Any]]:
        r = self._post(["sp_list", self.uid], "/api/stickers/packs/list")
        return (r or {}).get("packs", []) if isinstance(r, dict) else (r or [])

    def sticker_pack_add(self, pack_id: str) -> dict[str, Any]:
        return self._post(["sp_add", self.uid, pack_id], f"/api/stickers/packs/{self._q(pack_id)}/add")

    def sticker_pack_remove(self, pack_id: str) -> dict[str, Any]:
        return self._post(["sp_remove", self.uid, pack_id], f"/api/stickers/packs/{self._q(pack_id)}/remove")

    def sticker_pack_install(self, pack_id: str) -> dict[str, Any]:
        return self._post(["sp_install", self.uid, pack_id], f"/api/stickers/packs/{self._q(pack_id)}/install")

    def sticker_pack_uninstall(self, pack_id: str) -> dict[str, Any]:
        return self._post(["sp_uninstall", self.uid, pack_id], f"/api/stickers/packs/{self._q(pack_id)}/uninstall")

    # ---------------- медиа ----------------

    def media_presign_put(self, object_key: str) -> dict[str, Any]:
        return self._post(["media_put", self.uid, object_key], "/api/media/presign-put", object_key=object_key)

    def media_presign_get(self, object_key: str) -> dict[str, Any]:
        return self._post(["media_get", self.uid, object_key], "/api/media/presign-get", object_key=object_key)

    def avatar_url(self, file_id: str) -> str:
        return f"{self.base}/api/avatars/{self._q(file_id)}"

    # ---------------- голосовые каналы ----------------

    def _ice_servers(self) -> list[str]:
        """ICE/TURN серверы сайта (GET /api/ice, по cookie)."""
        import urllib.request

        req = urllib.request.Request(
            f"{self.base}/api/ice", headers={"Cookie": self.cookie or ""}
        )
        d = json.loads(self._opener().open(req, timeout=10).read())
        urls: list[str] = []
        for s in d.get("ice_servers", []):
            urls.extend(s.get("urls") or [])
        return urls

    def _ice_servers_full(self) -> list[dict[str, Any]]:
        """ICE-серверы целиком, с TURN username/credential (TTL 900с)."""
        import urllib.request

        req = urllib.request.Request(
            f"{self.base}/api/ice", headers={"Cookie": self.cookie or ""}
        )
        d = json.loads(self._opener().open(req, timeout=10).read())
        out = []
        for s in d.get("ice_servers", []):
            entry: dict[str, Any] = {"urls": s.get("urls")}
            if s.get("username"):
                entry["username"] = s["username"]
            if s.get("credential"):
                entry["credential"] = s["credential"]
            out.append(entry)
        return out

    def voice_join(self, channel_id: str, *, hold_ms: int = 15000) -> dict[str, Any]:
        """Войти в голосовой канал: WS voice_join → ticket → WebRTC до SFU.

        Держит сессию hold_ms мс и возвращает статус: сколько байт RTP принято,
        состояние ICE и события voice_state. Пока в канале никто не говорит,
        bytes_received будет 0 — это нормально.
        """
        import os

        ice = []
        try:
            ice = self._ice_servers()
        except Exception:
            pass
        env = dict(os.environ, LC_ICE=json.dumps(ice))
        proc = subprocess.run(
            ["node", str(HERE / "voice.mjs"), self.seed.hex(), self.uid,
             self.cookie, channel_id, "join", str(hold_ms)],
            capture_output=True, text=True, timeout=hold_ms / 1000 + 60,
            cwd=str(HERE), env=env,
        )
        out = proc.stdout.strip()
        if not out:
            raise LightCommError("voice_failed", proc.stderr.strip()[-300:], 0)
        return json.loads(out.splitlines()[-1])

    def voice_leave(self, channel_id: str) -> dict[str, Any]:
        """Выйти из голосового канала."""
        import os

        proc = subprocess.run(
            ["node", str(HERE / "voice.mjs"), self.seed.hex(), self.uid,
             self.cookie, channel_id, "leave"],
            capture_output=True, text=True, timeout=30, cwd=str(HERE),
            env=dict(os.environ, LC_ICE="[]"),
        )
        out = proc.stdout.strip()
        return json.loads(out) if out else {"ok": False, "error": proc.stderr[-200:]}

    def voice_listen(self, channel_id: str, *, record: str | None = None) -> subprocess.Popen:
        """Слушать голосовой канал в реальном времени (звук играет на этой машине).

        Запускает voice-listen.mjs в фоне; звук выводится через aplay/paplay.
        record: путь к .wav — параллельно писать запись.
        Остановка: proc.terminate() (корректно покидает канал) или Ctrl+C.

        Логика sid: сервер привязывает WS к session_id; делаем свежий login,
        чтобы cookie и session_id точно соответствовали друг другу, и берём
        id самой новой сессии (это и есть сессия свежего логина).
        """
        import os

        self.login(force=True)  # свежая cookie + новая сессия на сервере
        args = ["node", str(HERE / "voice-listen.mjs"), self.seed.hex(), self.uid,
                self.cookie, channel_id]
        if record:
            args += ["--record", record]
        try:
            sess = self.sessions_list()
            sess.sort(key=lambda s: s.get("created_at_ms", 0), reverse=True)
            sid = sess[0]["session_id"] if sess else None
        except Exception:
            sid = None
        env = dict(os.environ, LC_ICE=json.dumps(self._ice_servers()))
        if sid:
            env["LC_SID"] = sid
        proc = subprocess.Popen(
            args, cwd=str(HERE), env=env,
            stdin=subprocess.PIPE,  # stdout/stderr наследуются: видно [stats]/[speaking]
        )
        self._listeners.append((channel_id, proc))
        return proc

    def voice_stop(self, proc: subprocess.Popen | None = None) -> None:
        """Остановить слушателя (корректный выход из канала через SIGINT-обработчик)."""
        target = proc or (self._listeners[-1][1] if self._listeners else None)
        if target:
            target.terminate()
            self._listeners = [(c, p) for c, p in self._listeners if p is not target]

    def voice_channels(self, server_id: str | None = None) -> list[dict[str, Any]]:
        """Голосовые каналы (из workspace)."""
        return [
            ch for ch in self.server_channels(server_id)
            if str(ch.get("kind", "")).lower() == "voice"
        ]

    # ---------------- realtime: сообщения ----------------

    def _realtime(self, mode: str, *args: Any, timeout: float = 45.0) -> Any:
        """Запуск one-shot WS-сессии (realtime.mjs): вход по cookie,
        обфускация фреймов через lc.wasm. Возвращает распарсенный JSON."""
        if not self.cookie:
            self.login()
        import os

        env = dict(os.environ)
        try:
            sess = self.sessions_list()
            sess.sort(key=lambda s: s.get("created_at_ms", 0), reverse=True)
            env["LC_SID"] = sess[0]["session_id"]
        except Exception:
            pass
        proc = subprocess.run(
            ["node", str(HERE / "realtime.mjs"), self.seed.hex(), self.uid,
             self.cookie, mode, *(str(a) for a in args)],
            capture_output=True, text=True, timeout=timeout, env=env,
        )
        out = proc.stdout.strip()
        if not out:
            raise LightCommError("realtime_failed", proc.stderr.strip()[:300], 0)
        try:
            return json.loads(out.splitlines()[-1])
        except ValueError:
            return out

    def send_message(self, room_id: str, text: str, *, epoch: int = 1) -> dict[str, Any]:
        """Отправить сообщение от своего лица. Возвращает ack с server_seq."""
        r = self._realtime("send", room_id, epoch, text)
        if isinstance(r, dict) and r.get("ok"):
            return r["event"]
        raise LightCommError("send_failed", json.dumps(r, ensure_ascii=False)[:300], 0)

    def edit_message(self, room_id: str, server_seq: int, text: str, *, epoch: int = 1) -> dict[str, Any]:
        r = self._realtime("edit", room_id, epoch, server_seq, text)
        return r

    def delete_message(self, room_id: str, server_seq: int) -> dict[str, Any]:
        r = self._realtime("delete", room_id, server_seq)
        return r

    def fetch_messages(self, room_id: str, *, after_seq: int = 0, limit: int = 100,
                       wait_ms: int = 5000) -> list[dict[str, Any]]:
        """История комнаты (sync): список сообщений с sender_id, ts_ms, text, seq."""
        r = self._realtime("fetch", room_id, after_seq, limit, wait_ms)
        if not isinstance(r, dict) or not r.get("ok"):
            raise LightCommError("fetch_failed", json.dumps(r, ensure_ascii=False)[:300], 0)
        msgs: list[dict[str, Any]] = []
        for chunk in r.get("messages", []):
            msgs.extend(chunk.get("messages", []))
        return msgs

    def listen(self, wait_ms: int = 10000) -> list[dict[str, Any]]:
        """Послушать live-события (deliver/presence/...) wait_ms миллисекунд."""
        import tempfile

        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as f:
            path = f.name
        proc = subprocess.Popen(
            ["node", str(HERE / "realtime.mjs"), self.seed.hex(), self.uid,
             self.cookie or "", "listen", str(wait_ms)],
            stdout=open(path, "w"), stderr=subprocess.DEVNULL,
        )
        proc.wait(timeout=wait_ms / 1000 + 20)
        events = []
        for line in open(path):
            try:
                events.append(json.loads(line))
            except ValueError:
                pass
        os.unlink(path)
        return events


if __name__ == "__main__":
    import sys

    lc = LightComm()
    print(json.dumps(lc.login(), ensure_ascii=False, indent=2))
    if len(sys.argv) > 1:
        method = getattr(lc, sys.argv[1])
        print(json.dumps(method(*sys.argv[2:]), ensure_ascii=False, indent=2, default=str))
