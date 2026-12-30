#!/usr/bin/env python3
"""
Сбор контейнеров, сертификатов, входов и служебных сообщений на хосте для health_service. Запускает cron раз в минуту (README.md).
Только стандартная библиотека; нужны docker и openssl, для входов и сообщений - systemd. Приватные ключи не читает.
"""
import argparse
import glob
import hashlib
import json
import os
import pwd
import re
import ssl
import stat
import subprocess
import sys
from datetime import datetime, timedelta, timezone

from host_common import OUT_DIR, now as utc_now, run, systemd_time, write_json

DEFAULT_CERTS = "/var/lib/docker/volumes/*certbot*/_data/live/*/fullchain.pem"
JOURNAL_DAYS = 7
LOGIN_LIMIT = 200
MESSAGE_LIMIT = 200
MESSAGES_MAX_BYTES = 100_000  # все сообщения вместе: иначе длинные списки имён раздули бы отправку
ACCEPTED = re.compile(r"Accepted (\S+) for (.+) from (\S+) port \d+(?: ssh2)?(?:: .*?(SHA256:\S+).*)?")
OPENED = re.compile(r"pam_unix\((sshd|login|sudo|su)(?:-\w+)?:session\): session opened for user (.+?)(?:\(uid=\d+\))? by (.*)\(uid=(\d+)\)")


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


def setuid_root(path: str | None) -> bool:
    """Нет пути - процесс завершился раньше, чем журнал его записал: запись не отбрасываем."""
    if not path:
        return True
    try:
        st = os.stat(path)
    except OSError:
        return False
    return st.st_uid == 0 and bool(st.st_mode & stat.S_ISUID)


def user_name(uid: int, default: str) -> str:
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return default


def journal(since: datetime, *match: str) -> list[dict]:
    # _TRANSPORT=syslog: вывод контейнеров docker тоже может попадать в журнал от root, но другим путём.
    try:
        out = run("journalctl", "_TRANSPORT=syslog", *match, f"--since=@{int(since.timestamp())}", "-o", "json",
                  "--no-pager", "--output-fields=MESSAGE,SYSLOG_IDENTIFIER,_UID,_PID,_BOOT_ID,_EXE")
        return [json.loads(line) for line in out.split("\n") if line]
    except subprocess.CalledProcessError as e:
        if e.returncode == 1 and not e.stdout and not e.stderr:
            return []  # так journalctl -g сообщает, что совпадений нет
        raise


def entry_id(row: dict) -> dict:
    at = datetime.fromtimestamp(int(row["__REALTIME_TIMESTAMP"]) // 1_000_000, timezone.utc)
    return {"id": hashlib.sha256(row["__CURSOR"].encode()).hexdigest()[:24], "at": at.isoformat()}


def logins(now: datetime) -> dict:
    since = now - timedelta(days=JOURNAL_DAYS)
    # Минута запаса: у входа две строки, на границе окна вторая не должна остаться без первой.
    items, accepted = [], set()
    rows = journal(since - timedelta(minutes=1), "-t", "sshd", "-t", "sshd-session", "-t", "login", "-t", "su", "-t", "sudo",
                   "-g", r"^(Accepted |pam_unix\(\S+:session\): session opened )")
    for row in rows:
        text, uid = row.get("MESSAGE"), row.get("_UID")
        if not isinstance(text, str):
            continue
        item = {"service": "sshd", "user": None, "by": None, "ip": None, "method": None, "key": None}
        process = (row.get("_BOOT_ID"), row.get("_PID"))
        if m := ACCEPTED.fullmatch(text):
            if uid != "0" or not row["SYSLOG_IDENTIFIER"].startswith("sshd"):
                continue
            accepted.add(process)
            item.update(method=m[1], user=m[2], ip=m[3], key=m[4])
        elif m := OPENED.fullmatch(text):
            service, user, by, by_uid = m.groups()
            if service in ("su", "sudo"):
                # Чужим именем не назваться: _UID ставит ядро. logger отличается от su и sudo отсутствием setuid.
                if user != "root" or by_uid == "0" or uid not in ("0", by_uid) or not setuid_root(row.get("_EXE")):
                    continue
                item["by"] = user_name(int(by_uid), by or by_uid)
            elif uid != "0":
                continue
            elif service == "sshd" and process in accepted:
                accepted.remove(process)
                continue
            item.update(service=service, user=user)
        else:
            continue
        entry = {**entry_id(row), **item}
        if entry["at"] >= since.isoformat():
            items.append(entry)
    truncated = len(items) > LOGIN_LIMIT
    items.sort(key=lambda i: i["at"], reverse=True)
    # При обрезке сначала входы: частыми su и sudo их не вытеснить.
    items.sort(key=lambda i: i["service"] in ("su", "sudo"))
    items = sorted(items[:LOGIN_LIMIT], key=lambda i: i["at"], reverse=True)
    return {"at": now.isoformat(), "since": since.isoformat(), "truncated": truncated, "items": items}


def messages(now: datetime) -> dict:
    """Записи команды health-message (message.py), новые первыми."""
    since = now - timedelta(days=JOURNAL_DAYS)
    items, size, truncated = [], 0, False
    # --all: без него строка длиннее 4 КБ приходит пустой. Только здесь, где пишет root: иначе длинными
    # строками любой пользователь занял бы всю память.
    for row in reversed(journal(since, "--all", "_UID=0", "-t", "health_message")):
        try:
            data = json.loads(row["MESSAGE"])
            item = {**entry_id(row), **{k: data[k] for k in ("type", "text", "done", "failed")}}
            valid = isinstance(item["type"], str) and isinstance(item["text"], str | None) \
                and all(isinstance(item[k], list) and all(isinstance(n, str) for n in item[k]) for k in ("done", "failed"))
        except (ValueError, KeyError, TypeError):
            valid = False
        if not valid:
            continue  # под этой меткой написали не командой
        size += len(json.dumps(item))
        if items and (len(items) == MESSAGE_LIMIT or size > MESSAGES_MAX_BYTES):
            truncated = True
            break
        items.append(item)
    return {"at": now.isoformat(), "since": since.isoformat(), "truncated": truncated, "items": items}


def sessions(now: datetime) -> dict:
    items = []
    for line in run("loginctl", "list-sessions", "--no-legend", "--no-pager").splitlines():
        try:
            rows = run("loginctl", "show-session", line.split()[0]).splitlines()
        except Exception:
            continue  # сессия закрылась, пока собирали
        s = dict(row.split("=", 1) for row in rows if "=" in row)
        # Задания cron и служебные сессии systemd - не люди на сервере.
        if not s.get("Class", "").startswith("user") or s.get("Service") in ("cron", "crond"):
            continue
        items.append({"id": s["Id"], "user": s["Name"], "ip": s.get("RemoteHost") or None,
                      "service": s.get("Service") or None, "tty": s.get("TTY") or None,
                      "since": systemd_time(s["Timestamp"]).isoformat(), "state": s["State"]})
    return {"at": now.isoformat(), "items": items}


def section(title: str, collect, now: datetime) -> dict | None:
    try:
        return collect(now)
    except Exception as e:
        # Без текста исключения: в нём может оказаться строка журнала.
        print(f"{title} не собраны: {type(e).__name__}", file=sys.stderr)
        return None


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--out", default=OUT_DIR, help="папка, которую видит контейнер")
    p.add_argument("--certs", help=f"маска путей fullchain.pem, имя - папка файла; по умолчанию {DEFAULT_CERTS}")
    p.add_argument("--cert", action="append", default=[], metavar="ИМЯ=ПУТЬ", help="отдельный сертификат")
    p.add_argument("--logins", action="store_true", help="собирать входы на сервер и открытые сессии")
    args = p.parse_args()

    now = utc_now()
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
    write_json(args.out, "collected.json", {
        "containers": containers,
        "certificates": {"at": at, "items": [certificate(name, path, now) for name, path in certs]},
        "logins": section("Входы", logins, now) if args.logins else None,
        "sessions": section("Сессии", sessions, now) if args.logins else None,
        "messages": section("Сообщения", messages, now),
    })


if __name__ == "__main__":
    main()
