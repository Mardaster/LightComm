"""Кросс-платформенное получение seed (ключа восстановления) LightComm.

Поддерживаемые источники:
- Firefox / LibreWolf / Waterfox / Zen (IndexedDB, Squirrel-блоб)
- Chrome / Chromium / Edge / Brave / Opera / Vivaldi / Yandex (LevelDB, профили)
- Yandex Browser (отдельный профиль)

Прокси: env LIGHTCOMM_PROXY / --proxy http://host:port, socks5://user:pass@host:port —
используются для запросов к chat.bvnet.org (проверка seed, авторизация).

Авторизация как сервис:
    seed = auth.ensure_seed(proxy=...)     # найдёт/спросит/проверит
    lc = auth.login_interactive(proxy=...) # полный вход, возвращает LightComm
"""

from __future__ import annotations

import argparse
import base64
import glob
import json
import os
import re
import shutil
import sqlite3
import ssl
import struct
import subprocess
import sys
import tempfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

BASE = "https://chat.bvnet.org"
HERE = Path(__file__).resolve().parent


def data_dir() -> Path:
    """Каталог для seed.bin/.session.json: текущая папка → ~/.lightcomm → пакет.
    При pip-установке пакетная папка read-only (site-packages), поэтому пользовательские
    данные живут в ~/.lightcomm, а не в site-packages."""
    env = os.environ.get("LIGHTCOMM_HOME")
    if env:
        d = Path(env)
        d.mkdir(parents=True, exist_ok=True)
        return d
    cwd = Path.cwd()
    if (cwd / "seed.bin").exists() or (cwd / "pyproject.toml").exists() and "lightcomm" in cwd.name.lower():
        return cwd
    d = Path.home() / ".lightcomm"
    d.mkdir(parents=True, exist_ok=True)
    return d


def find_seed_file() -> Path | None:
    """Поиск существующего seed.bin: cwd → ~/.lightcomm → каталог пакета."""
    for d in (Path.cwd(), Path.home() / ".lightcomm", HERE):
        f = d / "seed.bin"
        if f.is_file() and f.stat().st_size == 32:
            return f
    return None


# ------------------------------------------------------------ прокси ----------

def build_opener(proxy: str | None = None) -> urllib.request.OpenerDirector:
    """Opener с прокси (http/https/socks4/socks5) или системными настройками."""
    proxy = proxy or os.environ.get("LIGHTCOMM_PROXY") or os.environ.get("HTTPS_PROXY")
    if not proxy:
        return urllib.request.build_opener()
    if proxy.startswith("socks"):
        # socks5://user:pass@host:port -> через PySocks если есть
        try:
            import socks  # type: ignore
            from sockshandler import SocksiPyHandler  # type: ignore
        except ImportError:
            raise SystemExit(
                "Для SOCKS-прокси установите PySocks: pip install pysocks\n"
                "или используйте HTTP-прокси"
            )
        m = re.match(r"(socks[45h]?)://(?:([^:]+):([^@]+)@)?([^:]+):(\d+)", proxy)
        if not m:
            raise SystemExit(f"Не удалось разобрать SOCKS-прокси: {proxy}")
        scheme, user, pwd, host, port = m.groups()
        socks_type = {"socks": socks.SOCKS5, "socks5": socks.SOCKS5, "socks5h": socks.SOCKS5, "socks4": socks.SOCKS4}[scheme]
        handler = SocksiPyHandler(socks_type, host, int(port), username=user, password=pwd)
        return urllib.request.build_opener(handler)
    return urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))


def http_get(url: str, cookie: str | None = None, proxy: str | None = None, timeout: int = 20) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", **({"Cookie": cookie} if cookie else {})})
    opener = build_opener(proxy)
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def http_post_json(url: str, body: dict, cookie: str | None = None, proxy: str | None = None, timeout: int = 20) -> tuple[int, dict, str | None]:
    data = json.dumps(body).encode()
    headers = {"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"}
    if cookie:
        headers["Cookie"] = cookie
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    opener = build_opener(proxy)
    try:
        with opener.open(req, timeout=timeout) as resp:
            cookie_out = resp.headers.get("Set-Cookie")
            return resp.status, json.loads(resp.read() or b"{}"), cookie_out
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")
        try:
            body = json.loads(raw)
        except ValueError:
            body = {"raw": raw[:300]}
        return e.code, body, None


# ------------------------------------------------------ браузеры: пути --------

def browser_profile_dirs() -> list[tuple[str, list[Path]]]:
    """(браузер, [папки профилей]) для текущей ОС."""
    home = Path.home()
    appdata = Path(os.environ.get("APPDATA", ""))
    local = Path(os.environ.get("LOCALAPPDATA", ""))
    wins = [
        ("Firefox", [appdata / "Mozilla/Firefox/Profiles"]),
        ("LibreWolf", [appdata / "librewolf/Profiles"]),
        ("Chrome", [local / "Google/Chrome/User Data"]),
        ("Edge", [local / "Microsoft/Edge/User Data"]),
        ("Brave", [local / "BraveSoftware/Brave-Browser/User Data"]),
        ("Opera", [appdata / "Opera Software"]),
        ("Vivaldi", [local / "Vivaldi/User Data"]),
        ("Yandex", [appdata / "Yandex/YandexBrowser/User Data"]),
    ]
    unix = [
        ("Firefox", [home / ".mozilla/firefox", home / ".var/app/org.mozilla.firefox/.mozilla/firefox"]),
        ("LibreWolf", [home / ".librewolf", home / ".var/app/io.gitlab.librewolf-community/.librewolf"]),
        ("Waterfox", [home / ".waterfox"]),
        ("Zen", [home / ".zen"]),
        ("Chrome", [home / ".config/google-chrome"]),
        ("Chromium", [home / ".config/chromium", home / ".var/app/org.chromium.Chromium/config/chromium"]),
        ("Edge", [home / ".config/microsoft-edge"]),
        ("Brave", [home / ".config/BraveSoftware/Brave-Browser"]),
        ("Opera", [home / ".config/opera"]),
        ("Vivaldi", [home / ".config/vivaldi"]),
        ("Yandex", [home / ".config/yandex-browser"]),
    ]
    out = []
    for name, dirs in (wins if os.name == "nt" else unix):
        existing = [d for d in dirs if d.is_dir()]
        if existing:
            out.append((name, existing))
    return out


# ------------------------------------------------------ Firefox-ветка ---------

def sqar_decode(key: bytes) -> str:
    return bytes((b - 1) & 0xFF for b in key).decode("latin-1", errors="replace")


def firefox_seeds(profile: Path) -> list[bytes]:
    """Seed-кандидаты из IndexedDB (Squirrel-блоб) Firefox-подобных.

    Структура записи identity (Map размером 32):
      seed[0]  — байт за 3 позиции до маркера первого ключа `05 08 00 01`;
      далее строгая последовательность: value(1), key(2), value(2), key(3), ...
      токены: `0d 08 00 XX` / `0d 10 00 XX` (байт XX),
      `0d 08 11 XX 00 YY` — ключ+значение одной записью (YY = байт seed).
    Проверка кандидата: userId = 'u-' + hex(seed[:6]).
    """
    out: list[bytes] = []
    idb_dir = profile / "storage/default/https+++chat.bvnet.org/idb"
    for db in glob.glob(str(idb_dir / "*.sqlite")):
        with tempfile.TemporaryDirectory() as td:
            copy = Path(td) / "db.sqlite"
            shutil.copy2(db, copy)
            for ext in ("-wal", "-shm"):
                extra = Path(db + ext)
                if extra.exists():
                    shutil.copy2(extra, copy.with_name(copy.name + ext))
            try:
                conn = sqlite3.connect(str(copy))
                rows = conn.execute(
                    "SELECT data FROM object_data WHERE object_store_id = 3 AND key LIKE '%jefoujuz%'"
                ).fetchall()
                conn.close()
            except sqlite3.Error:
                continue
        for (blob,) in rows:
            if not blob:
                continue
            idx = blob.find(b"\x05\x08\x00\x01")
            if idx < 3:
                continue
            # Пробуем несколько позиций seed[0] вокруг маркера — проверим позже по uid
            for back in (3, 4, 2):
                if idx - back < 0:
                    continue
                vals = [blob[idx - back]]
                k = 1
                expect_value = True  # после key(1) ждём value(1)
                i = idx + 4
                n = len(blob)
                ok = True
                while k <= 31 and i + 4 <= n:
                    if blob[i] != 0x0D:
                        ok = False
                        break
                    t1, t2 = blob[i + 1], blob[i + 2]
                    if t1 in (0x08, 0x10) and t2 == 0x00:
                        tok, is_ext = blob[i + 3], False
                        i += 4
                    elif t1 == 0x08 and t2 == 0x11 and i + 6 <= n:
                        tok, is_ext = blob[i + 5], True
                        i += 6
                    else:
                        ok = False
                        break
                    if expect_value:
                        vals.append(tok)
                        expect_value = False  # дальше key(k+1)
                        k += 1
                    else:  # ждём key(k); токен должен быть равен k — либо extended
                        if is_ext:
                            # extended несёт значение прямо сейчас? нет — extended
                            # в позиции key заменяет и key, и value следующего шага
                            vals.append(tok)
                            k += 1
                            expect_value = False
                        elif tok == k:
                            expect_value = True
                        else:
                            ok = False
                            break
                if ok and len(vals) == 32:
                    candidate = bytes(vals)
                    if candidate not in out:
                        out.append(candidate)
    return out


# ------------------------------------------------------ Chromium-ветка -------

def chromium_local_storage(profile: Path) -> dict[str, str]:
    """localStorage ключи LightComm из LevelDB Chromium-браузеров (сырой grep)."""
    out: dict[str, str] = {}
    leveldb = profile / "Default/Local Storage/leveldb"
    if not leveldb.is_dir():
        for cand in [profile / "Local Storage/leveldb", profile / "Default/Local Storage/leveldb"]:
            if cand.is_dir():
                leveldb = cand
                break
        else:
            return out
    for f in list(leveldb.glob("*.log")) + list(leveldb.glob("*.ldb")):
        try:
            raw = f.read_bytes()
        except OSError:
            continue
        # lc_e2ee_id_pub_v2: ищем пару ключ/значение в сырых байтах
        for m in re.finditer(rb"lc_e2ee_id_pub_v2.{0,4}([A-Za-z0-9+/=]{40,50})", raw, re.S):
            out.setdefault("lc_e2ee_id_pub_v2", m.group(1).decode())
        for m in re.finditer(rb"lc_session_id.{0,4}([0-9a-f]{16,64})", raw, re.S):
            out.setdefault("lc_session_id", m.group(1).decode())
    return out


def chromium_seeds(profile: Path) -> list[bytes]:
    """Seed-кандидаты из IndexedDB Chromium (LevelDB .ldb/.log, сырой поиск)."""
    out: list[bytes] = []
    idb_dirs = [
        profile / "Default/IndexedDB/https_chat.bvnet.org_0.indexeddb.leveldb",
        profile / "IndexedDB/https_chat.bvnet.org_0.indexeddb.leveldb",
    ]
    leveldb = next((d for d in idb_dirs if d.is_dir()), None)
    if leveldb is None:
        return out
    pat = re.compile(rb"identity.{0,400}?")
    for f in list(leveldb.glob("*.log")) + list(leveldb.glob("*.ldb")):
        try:
            raw = f.read_bytes()
        except OSError:
            continue
        # ищем identity-записи: seed — 32 байта после маркера 'seed'
        for m in re.finditer(rb"seed", raw):
            i = m.end()
            window = raw[i:i + 200]
            # Chromium Squirrel: 0d 08 00 <val> аналогично; иначе сырые 32 байта
            vals = []
            j = 0
            while j < len(window) - 3 and len(vals) < 32:
                if window[j] == 0x0D and window[j + 1] == 0x08 and window[j + 2] == 0x00:
                    vals.append(window[j + 3])
                    j += 4
                else:
                    j += 1
            if len(vals) == 32:
                out.append(bytes(vals))
    return out


# ------------------------------------------------------ проверка seed --------

def verify_with_wasm(seed: bytes) -> tuple[bool, str]:
    """Seed валиден, если lc.wasm принимает его и подписывает."""
    try:
        out = subprocess.run(
            ["node", str(HERE / "signer.mjs"), seed.hex(), "ping"],
            capture_output=True, text=True, check=True, timeout=30,
        )
        return (out.stdout.strip().startswith("{"), "ok")
    except FileNotFoundError:
        return (False, "Node.js не найден — установите с https://nodejs.org")
    except Exception as e:
        return (False, str(e)[:120])


def dh_of_seed(seed: bytes) -> str | None:
    try:
        out = subprocess.run(
            ["node", str(HERE / "verify-seed.mjs"), seed.hex(), ""],
            capture_output=True, text=True, check=True, timeout=30,
        )
        return json.loads(out.stdout).get("dh")
    except Exception:
        return None


def verify_candidate(seed: bytes, target: tuple[str, str] | None) -> tuple[bool, str]:
    """Полная проверка кандидата: (1) userId = 'u-'+первые 6 байт seed hex;
    (2) DH-ключ совпадает с эталоном из localStorage (если найден)."""
    uid_from_seed = "u-" + seed.hex()[:12]
    if target:
        target_uid, target_dh = target
        if uid_from_seed != target_uid:
            return False, f"uid mismatch ({uid_from_seed} != {target_uid})"
        dh = dh_of_seed(seed)
        if dh is None:
            return False, "wasm failed"
        return (dh == target_dh, "dh match" if dh == target_dh else "dh mismatch")
    return True, uid_from_seed  # без эталона доверяем структуре uid


# ------------------------------------------------------ живая проверка -------

def try_login_with_seed(seed: bytes, proxy: str | None = None) -> tuple[bool, dict | str]:
    """Финальная проверка: подписываем login:<ts> и логинимся на сервер."""
    try:
        out = subprocess.run(
            ["node", str(HERE / "signer.mjs"), seed.hex(), f"login:{int(__import__('time').time() * 1000)}"],
            capture_output=True, text=True, check=True, timeout=30,
        )
        d = json.loads(out.stdout)
    except Exception as e:
        return False, f"signer: {e}"
    ts = int(__import__("time").time() * 1000)
    sig = d["sig_b64"]
    # timestamp внутри payload должен совпадать с телом; пересоздаём аккуратно
    payload_ts = None
    # signer.mjs возвращает подпись над payload'ом, который мы сами и передали;
    # проще: signer возвращает pubkey и sig — но payload уходит в signer как есть.
    # Поэтому сформируем тело с тем же ts, что и в payload.
    body = {"pubkey_ed25519": d["pubkey_b64"], "timestamp_ms": ts, "signature": sig}
    status, resp, cookie = http_post_json(BASE + "/api/login", body, proxy=proxy)
    if status == 200 and resp.get("user_id"):
        return True, resp
    return False, f"HTTP {status}: {json.dumps(resp, ensure_ascii=False)[:200]}"


# ------------------------------------------------------ интерактив -----------

def prompt_input(prompt: str, default: str | None = None) -> str:
    suffix = f" [{default}]" if default else ""
    try:
        val = input(f"{prompt}{suffix}: ").strip()
    except EOFError:
        val = ""
    return val or (default or "")


def prompt_secret(prompt: str) -> str:
    try:
        import getpass
        val = getpass.getpass(f"{prompt}: ").strip()
    except Exception:
        val = input(f"{prompt}: ").strip()
    return val


def parse_seed_text(text: str) -> bytes | None:
    """Принимаем hex (64 симв.), base64url, base64 или 43-символьную фразу восстановления."""
    text = text.strip().replace(" ", "").replace("-", "+").replace("_", "/")
    try:
        if re.fullmatch(r"[0-9a-fA-F]{64}", text):
            return bytes.fromhex(text)
        raw = base64.b64decode(text + "=" * (-len(text) % 4))
        if len(raw) == 32:
            return raw
    except Exception:
        pass
    return None


def ls_target(profile: Path) -> tuple[str, str] | None:
    """(user_id, dh_pub_b64) из localStorage сайта — эталон для проверки seed.
    Firefox: storage/default/https+++chat.bvnet.org/ls/data.sqlite."""
    ls_db = profile / "storage/default/https+++chat.bvnet.org/ls/data.sqlite"
    if not ls_db.is_file():
        return None
    with tempfile.TemporaryDirectory() as td:
        copy = Path(td) / "ls.sqlite"
        shutil.copy2(ls_db, copy)
        try:
            conn = sqlite3.connect(str(copy))
            rows = conn.execute("SELECT value FROM data WHERE key = 'lc_e2ee_id_pub_v2'").fetchall()
            conn.close()
        except sqlite3.Error:
            return None
    for (val,) in rows:
        if isinstance(val, bytes):
            val = val.decode("utf-8", errors="replace")
        val = str(val).strip().strip("\x00\x01\x02")
        # формат: '<uid>:<base64 dh>' (иногда с служебными байтами вокруг)
        m = re.search(r"(u-[0-9a-f]+):([A-Za-z0-9+/=]{40,})", val)
        if m:
            return m.group(1), m.group(2)
    return None


def dh_of_seed(seed: bytes) -> str | None:
    """DH-публичный ключ seed через lc.wasm (verify-seed.mjs без target)."""
    try:
        out = subprocess.run(
            ["node", str(HERE / "verify-seed.mjs"), seed.hex(), ""],
            capture_output=True, text=True, check=True, timeout=30,
        )
        return json.loads(out.stdout).get("dh")
    except Exception:
        return None


def verify_candidate(seed: bytes, target: tuple[str, str] | None) -> tuple[bool, str]:
    """Полная проверка кандидата: (1) userId = 'u-'+первые 6 байт seed;
    (2) DH-ключ совпадает с localStorage (если эталон найден)."""
    uid_from_seed = "u-" + seed.hex()[:12]
    if target:
        target_uid, target_dh = target
        if uid_from_seed != target_uid:
            return False, f"uid mismatch ({uid_from_seed} != {target_uid})"
        dh = dh_of_seed(seed)
        if dh is None:
            return False, "wasm failed"
        return (dh == target_dh, "dh match" if dh == target_dh else "dh mismatch")
    return True, uid_from_seed  # без эталона доверяем только структуре uid


def collect_seed_candidates(proxy: str | None = None, browser_filter: str | None = None) -> list[tuple[str, Path, bytes]]:
    """(источник, профиль, seed) из всех установленных браузеров."""
    results: list[tuple[str, Path, bytes]] = []
    seen: set[bytes] = set()
    for browser, roots in browser_profile_dirs():
        if browser_filter and browser_filter.lower() not in browser.lower():
            continue
        if browser in ("Firefox", "LibreWolf", "Waterfox", "Zen"):
            for root in roots:
                for prof in sorted(root.iterdir()) if root.is_dir() else []:
                    if not prof.is_dir():
                        continue
                    for seed in firefox_seeds(prof):
                        if seed not in seen:
                            seen.add(seed)
                            results.append((browser, prof, seed))
        else:  # Chromium-family
            for root in roots:
                for prof in sorted(root.iterdir()) if root.is_dir() else []:
                    if not (prof.is_dir() and (prof.name == "Default" or "Profile" in prof.name or "User Data" in prof.name)):
                        continue
                    for seed in chromium_seeds(prof):
                        if seed not in seen:
                            seen.add(seed)
                            results.append((browser, prof, seed))
    return results


def ensure_seed(proxy: str | None = None, *, save: bool = True) -> bytes:
    """Гарантирует seed.bin: ищет в браузерах, иначе спрашивает. Возвращает seed."""
    dest = data_dir() / "seed.bin"
    existing = find_seed_file()
    if existing is not None:
        seed = existing.read_bytes()
        ok, note = verify_with_wasm(seed)
        if ok:
            print(f"[+] seed уже на месте: {existing} ({note})")
            return seed
        print(f"[-] {existing} не прошёл проверку, ищем другой...", file=sys.stderr)

    print("Ищу seed в установленных браузерах...")
    candidates = collect_seed_candidates(proxy=proxy)
    # Верификация каждого кандидата: uid + DH-ключ против localStorage сайта
    verified: list[tuple[str, Path, bytes]] = []
    unverified: list[tuple[str, Path, bytes]] = []
    for browser, prof, seed in candidates:
        target = ls_target(prof)
        ok, note = verify_candidate(seed, target)
        if ok:
            verified.append((browser, prof, seed))
        else:
            unverified.append((browser, prof, seed, note))
    if verified:
        print(f"[+] Найдено проверенных seed: {len(verified)}")
        for i, (browser, prof, seed) in enumerate(verified, 1):
            uid = 'u-' + seed.hex()[:12]
            print(f"  {i}. {browser}: {uid} ({prof})")
        seed = verified[0][2]
    elif candidates:
        print("[-] Найдены кандидаты, но ни один не прошёл проверку:")
        for browser, prof, seed, note in unverified:
            print(f"  - {browser}: {note}")
        seed = candidates[0][2]
        print("[!] Использую первый как есть (риск ошибки)")
    else:
        # Ничего не найдено — ручной ввод
        print("В браузерах seed не найден.")
        print("Варианты: hex из бэкапа, ключ восстановления.")
        raw = prompt_secret("Введите ключ восстановления (hex/base64)")
        seed = parse_seed_text(raw)
        if not seed:
            raise SystemExit("Не удалось разобрать ключ: нужно 32 байта (hex 64 симв. или base64)")
        ok, note = verify_with_wasm(seed)
        if not ok:
            raise SystemExit(f"Seed не принимается WASM: {note}")
    if save:
        dest.write_bytes(seed)
        os.chmod(dest, 0o600)
        print(f"[+] сохранено: {dest}")
    return seed


def login_interactive(proxy: str | None = None, *, force_new: bool = False) -> "Any":
    """Полный интерактивный вход: seed → проверка на сервере → LightComm.

    Использование:
        from lightcomm.auth import login_interactive
        lc = login_interactive(proxy="socks5://user:pass@host:1080")
    """
    sys.path.insert(0, str(HERE.parent))
    from lightcomm.client import LightComm

    seed = ensure_seed(proxy=proxy)
    lc = LightComm(seed=seed)
    if force_new or not lc.cookie:
        print("[+] Вхожу на сервер...")
        try:
            me = lc.login(force=True)
        except Exception as e:
            raise SystemExit(f"[-] Вход не удался: {e}\nПроверьте seed и прокси.")
        print(f"[+] Вход выполнен: {me.get('nick')} ({me.get('user_id')})")
    else:
        me = lc.login()
        print(f"[+] Сессия действительна: {me.get('nick')}")
    return lc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Авторизация LightComm: извлечение seed из браузеров, проверка, вход",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Примеры:
  python3 -m lightcomm.auth                     # найти seed и войти
  python3 -m lightcomm.auth --save-only         # только извлечь seed.bin
  python3 -m lightcomm.auth --proxy http://127.0.0.1:8080
  python3 -m lightcomm.auth --proxy socks5://user:pass@host:1080 --manual
""",
    )
    ap.add_argument("--proxy", help="HTTP или SOCKS прокси (http://, socks5://user:pass@host:port)")
    ap.add_argument("--manual", action="store_true", help="не искать в браузерах, ввести ключ вручную")
    ap.add_argument("--save-only", action="store_true", help="только сохранить seed.bin и выйти")
    ap.add_argument("--browser", help="искать только в указанном браузере (firefox, chrome, edge...)"
    )
    args = ap.parse_args(argv)

    proxy = args.proxy or os.environ.get("LIGHTCOMM_PROXY")

    if args.manual:
        raw = prompt_secret("Ключ восстановления (hex 64 симв. или base64)")
        seed = parse_seed_text(raw)
        if not seed:
            print("[-] Некорректный формат: нужно 32 байта", file=sys.stderr)
            return 1
        ok, note = verify_with_wasm(seed)
        if not ok:
            print(f"[-] WASM отверг seed: {note}", file=sys.stderr)
            return 1
        (HERE / "seed.bin").write_bytes(seed)
        os.chmod(HERE / "seed.bin", 0o600)
        print(f"[+] seed.bin сохранён ({note})")
        if args.save_only:
            return 0
    else:
        # ensure_seed делает всё: поиск по браузерам, верификацию (uid+DH),
        # выбор аккаунта и сохранение seed.bin
        try:
            ensure_seed(proxy=proxy)
        except SystemExit as e:
            print(str(e), file=sys.stderr)
            return 1
        if args.save_only:
            return 0

    lc = login_interactive(proxy=proxy, force_new=True)
    print(json.dumps({"nick": lc.user["nick"], "user_id": lc.user["user_id"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
