"""Общее для collect.py и ssh_access.py на хосте; parse_address нужен и контейнеру. Только стандартная библиотека."""
import ipaddress
import json
import os
import subprocess
from datetime import datetime, timezone

OUT_DIR = "/var/lib/health_service"
GID = 8620  # группа контейнера, закреплена в Dockerfile


def run(*cmd: str) -> str:
    # У cron в PATH нет sbin. TZ и LC_ALL - чтобы время и тексты не зависели от настроек сервера.
    env = {**os.environ, "PATH": os.environ.get("PATH", "/usr/bin:/bin") + ":/usr/sbin:/sbin", "TZ": "UTC", "LC_ALL": "C.UTF-8"}
    return subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=20, check=True, env=env).stdout


def now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def systemd_time(text: str) -> datetime:
    """«Fri 2026-12-25 04:18:20 UTC» из systemctl и loginctl."""
    return datetime.strptime(" ".join(text.split()[1:3]), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)


def write_json(folder: str, name: str, data: dict) -> None:
    """Файл целиком или никак; читают root и группа контейнера."""
    os.makedirs(folder, exist_ok=True)
    target = os.path.join(folder, name)
    tmp = f"{target}.{os.getpid()}.tmp"
    try:
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
            json.dump(data, f)
            os.fchown(f.fileno(), 0, GID)
            os.fchmod(f.fileno(), 0o640)
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def parse_address(text) -> str | None:
    """Один IPv4 или IPv6 в обычной записи; сеть, маска, петля и всё прочее - None."""
    try:
        ip = ipaddress.ip_address(text if isinstance(text, str) else "")
    except ValueError:
        return None
    # IPv4 внутри IPv6 sshd сверяет как обычный IPv4: такая строка в списке не сработала бы.
    if ip.is_loopback or "%" in text or getattr(ip, "ipv4_mapped", None):
        return None
    return str(ip)
