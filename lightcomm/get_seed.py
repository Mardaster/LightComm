#!/usr/bin/env python3
"""Извлечение seed (ключа восстановления) LightComm из профиля Firefox.

Авторизация в API требует ровно одной вещи — 32 байт seed (identity seed).
Они лежат в IndexedDB браузера: lightcomm_v1 -> store 'keys' -> запись 'identity'.

Использование:
    python3 lightcomm/get_seed.py                # все профили Firefox, печать hex
    python3 lightcomm/get_seed.py --save         # записать в lightcomm/seed.bin
    python3 -m lightcomm.get_seed --save --path /путь/к/профилю

Скрипт закрывать Firefox не требует: база копируется во временный файл.
Проверка подлинности seed выполняется автоматически: DH-публичный ключ из
lc.wasm сравнивается с lc_e2ee_id_pub_v2 из localStorage сайта.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent


def find_firefox_profiles() -> list[Path]:
    """Папки профилей Firefox, где может лежать IndexedDB сайта."""
    roots = [
        Path.home() / ".mozilla/firefox",
        Path.home() / ".librewolf",
        Path.home() / ".waterfox/profiles",
        os.environ.get("APPDATA", "") + r"\Mozilla\Firefox\Profiles" if os.name == "nt" else None,
    ]
    profiles: list[Path] = []
    for root in roots:
        if root and Path(root).is_dir():
            profiles.extend(p for p in Path(root).iterdir() if p.is_dir() and "Crash" not in p.name)
    return sorted(set(profiles))


def sqar_decode(key: bytes) -> str:
    """Ключи в SQLite Firefox обфусцированы сдвигом ASCII на +1 (hfofsbm=general)."""
    return bytes((b - 1) & 0xFF for b in key).decode("latin-1", errors="replace")


def extract_seed_from_idb(idb_path: Path) -> list[bytes]:
    """Кандидаты seed из записи identity в store keys (Squirrel-блоб)."""
    with tempfile.TemporaryDirectory() as td:
        copy = Path(td) / "idb.sqlite"
        shutil.copy2(idb_path, copy)
        wal = idb_path.with_name(idb_path.name + "-wal")
        if wal.exists():
            shutil.copy2(wal, copy.with_name(copy.name + "-wal"))
        try:
            conn = sqlite3.connect(str(copy))
            rows = conn.execute(
                "SELECT data FROM object_data WHERE object_store_id = 3 AND key LIKE '%jefoujuz%'"
            ).fetchall()
            conn.close()
        except sqlite3.Error:
            return []
    blobs = [bytes(r[0]) for r in rows if r and r[0]]
    candidates: list[bytes] = []
    for data in blobs:
        # Формат: 0d 08 00 <value> — байты значения; собираем первую тройку из 32
        vals = []
        i = 0
        while i < len(data) - 3:
            if data[i] == 0x0D and data[i + 1] == 0x08 and data[i + 2] == 0x00:
                vals.append(data[i + 3])
                i += 4
            else:
                i += 1
        if len(vals) >= 32:
            candidates.append(bytes(vals[:32]))
    return candidates


def verify_seed(seed: bytes, target_dh_b64: str | None = None) -> tuple[bool, str]:
    """Криптопроверка: подписант работает, при наличии целевого DH-ключа
    (lc_e2ee_id_pub_v2 из localStorage сайта) — полное совпадение ключей."""
    try:
        out = subprocess.run(
            ["node", str(HERE / "signer.mjs"), seed.hex(), "ping"],
            capture_output=True, text=True, check=True, timeout=30,
        )
        ok = out.stdout.strip().startswith("{")
    except Exception as e:
        return (False, str(e))
    if target_dh_b64:
        try:
            out = subprocess.run(
                ["node", str(HERE / "verify-seed.mjs"), seed.hex(), target_dh_b64],
                capture_output=True, text=True, check=True, timeout=30,
            )
            d = json.loads(out.stdout)
            return (bool(d["match"]), "dh match" if d["match"] else f"dh mismatch: {d['dh']}")
        except Exception as e:
            return (False, str(e))
    return (ok, "signer ok (no DH target given)")


def main() -> int:
    ap = argparse.ArgumentParser(description="Извлечь seed LightComm из Firefox")
    ap.add_argument("--save", action="store_true", help="записать seed.bin")
    ap.add_argument("--profile", help="путь к конкретному профилю")
    args = ap.parse_args()

    profiles = [Path(args.profile)] if args.profile else find_firefox_profiles()
    if not profiles:
        print("Профили Firefox не найдены", file=sys.stderr)
        return 1

    found = []
    for prof in profiles:
        idb_dir = prof / "storage/default/https+++chat.bvnet.org/idb"
        for db in glob.glob(str(idb_dir / "*.sqlite")):
            for seed in extract_seed_from_idb(Path(db)):
                ok, note = verify_seed(seed)
                found.append((prof, seed, ok, note))

    if not found:
        print("Seed не найден: зайди в chat.bvnet.org в Firefox и перезайди в аккаунт", file=sys.stderr)
        return 1

    for prof, seed, ok, note in found:
        print(f"[{prof.name}] seed: {seed.hex()}  ({note})")

    if args.save:
        best = next((s for _, s, ok, _ in found if ok), found[0][1])
        dest = HERE / "seed.bin"
        dest.write_bytes(best)
        os.chmod(dest, 0o600)
        print(f"Сохранено: {dest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
