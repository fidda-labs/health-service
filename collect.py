#!/usr/bin/env python3
"""
Сбор контейнеров и сертификатов на хосте для health_service. Запускает cron раз в минуту (README.md).
Только стандартная библиотека; нужны docker и openssl. Приватные ключи не читает.
"""
import argparse
import glob
import json
import os
import re
import ssl
import subprocess
import sys
from datetime import datetime, timezone

DEFAULT_CERTS = "/var/lib/docker/volumes/*certbot*/_data/live/*/fullchain.pem"


def run(*cmd: str) -> str:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=20, check=True).stdout


def container(line: str) -> dict:
    name, state, status = line.split("\t")
    health = re.search(r"\((?:health: )?(healthy|unhealthy|starting)\)", status)
    return {"name": name, "state": state, "health": health and health.group(1), "status": status}


def certificate(name: str, path: str, now: datetime) -> dict:
    try:
        out = run("openssl", "x509", "-in", path, "-noout", "-enddate", "-ext", "subjectAltName")
        end = re.search(r"notAfter=(.+)", out).group(1)
        not_after = datetime.fromtimestamp(ssl.cert_time_to_seconds(end), timezone.utc)
    except Exception as e:
        print(f"Сертификат {name} не прочитан: {e}", file=sys.stderr)
        return {"name": name, "domains": [], "not_after": None, "days_left": None}
    return {"name": name, "domains": re.findall(r"DNS:([^,\s]+)", out),
            "not_after": not_after.isoformat(), "days_left": (not_after - now).days}


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--out", default="/var/lib/health_service", help="папка, которую видит контейнер")
    p.add_argument("--certs", help=f"маска путей fullchain.pem, имя - папка файла; по умолчанию {DEFAULT_CERTS}")
    p.add_argument("--cert", action="append", default=[], metavar="ИМЯ=ПУТЬ", help="отдельный сертификат")
    args = p.parse_args()

    now = datetime.now(timezone.utc).replace(microsecond=0)
    at = now.isoformat()

    try:
        lines = run("docker", "ps", "-a", "--format", "{{.Names}}\t{{.State}}\t{{.Status}}").splitlines()
        containers = {"at": at, "items": sorted(map(container, lines), key=lambda c: c["name"])}
    except Exception as e:
        print(f"Контейнеры не собраны: {e}", file=sys.stderr)
        containers = None

    mask = DEFAULT_CERTS if args.certs is None else args.certs
    found = sorted(glob.glob(mask))
    # Маску не задавали, но есть --cert: сертификаты указаны только им, пустая маска - не ошибка.
    if not found and (args.certs or (args.certs is None and not args.cert)):
        print(f"По маске сертификатов ничего не найдено: {mask}", file=sys.stderr)
    certs = [(os.path.basename(os.path.dirname(path)), path) for path in found]
    certs += [tuple(c.split("=", 1)) for c in args.cert]
    data = {"containers": containers,
            "certificates": {"at": at, "items": [certificate(name, path, now) for name, path in certs]}}

    os.makedirs(args.out, exist_ok=True)
    target = os.path.join(args.out, "collected.json")
    tmp = f"{target}.{os.getpid()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.chmod(tmp, 0o644)  # контейнер читает не от root
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


if __name__ == "__main__":
    main()
