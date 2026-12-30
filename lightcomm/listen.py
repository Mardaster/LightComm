#!/usr/bin/env python3
"""CLI для прослушивания голосового канала LightComm.

Запуск (из папки LightComm):

    python3 -m lightcomm.listen <channel_id> [--record out.wav] [--list]

Примеры:

    python3 -m lightcomm.listen main_tetst_1797938151605
    python3 -m lightcomm.listen main_tetst_1797938151605 --record zapis.wav
    python3 -m lightcomm.listen --list          # показать голосовые каналы

Остановка: Ctrl+C (корректно покидает канал).
Звук воспроизводится через aplay (ALSA) или paplay --pulse.
"""

import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from lightcomm.client import LightComm  # noqa: E402


def main() -> int:
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        print(__doc__)
        return 0

    lc = LightComm()
    lc.login()
    print(f"[+] вход выполнен: {lc.user['nick']}", file=sys.stderr)

    if args[0] == "--list":
        for srv in lc.workspace():
            for ch in srv.get("channels", []):
                if str(ch.get("kind", "")).lower() == "voice":
                    print(f"{ch['channel_id']}  {ch['name']}")
        return 0

    channel_id = args[0]
    record = None
    if "--record" in args:
        i = args.index("--record")
        record = args[i + 1] if i + 1 < len(args) else "record.wav"

    proc = lc.voice_listen(channel_id, record=record)
    print(f"[+] слушаю {channel_id} — Ctrl+C для выхода", file=sys.stderr)
    if record:
        print(f"[+] запись в {record}", file=sys.stderr)
    try:
        proc.wait()
    except KeyboardInterrupt:
        pass
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
