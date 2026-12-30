#!/usr/bin/env python3
"""
Вход по SSH: показ настроек и список адресов, с которых разрешён вход по паролю. Запускает cron
от root раз в минуту (README.md). Только стандартная библиотека; нужны sshd и systemd.

  ssh_access.py                      только показ, настройки не меняются
  ssh_access.py --manage             ещё и применить заявку из контейнера
  ssh_access.py init --address IP    один раз, вручную: закрыть вход по паролю всем, кроме адресов
"""
import argparse
import fcntl
import glob
import ipaddress
import json
import os
import re
import shlex
import socket
import stat
import sys
import time

from host_common import OUT_DIR, now, parse_address, run, systemd_time, write_json

SSH_DIR = "/etc/ssh"
CONFIG = f"{SSH_DIR}/sshd_config"
LIST_FILE = f"{SSH_DIR}/sshd_config.d/00-password-whitelist.conf"
REQUEST_FILE = "/var/lib/health_service_requests/request.json"
LOCK_FILE = "/run/health_service_ssh.lock"
STRANGER = "192.0.2.1"  # документационный адрес: ни у кого такого нет
ADDRESS_LIMIT = 20
CHANGES_LIMIT = 20
REQUEST_MAX_BYTES = 4096
REQUEST_TTL_S = 300


class Refused(Exception):
    """Отказ с кодом результата."""


# --- Настройки sshd ---

def parse_list(text: str) -> tuple[list[str], bool] | None:
    """(адреса, есть ли строка KbdInteractiveAuthentication no); файл не по шаблону - None."""
    lines = [" ".join(line.split()) for line in text.splitlines()]
    lines = [line.lower() for line in lines if line and not line.startswith("#")]
    kbd = "kbdinteractiveauthentication no" in lines[:2]
    if kbd:
        lines.remove("kbdinteractiveauthentication no")
    match = re.fullmatch(r"match address (\S+)", lines[1]) if len(lines) == 3 else None
    if not match or lines[0] != "passwordauthentication no" or lines[2] != "passwordauthentication yes":
        return None
    addresses = match[1].split(",")
    try:
        for address in addresses:
            ipaddress.ip_network(address)
    except ValueError:
        return None
    return addresses, kbd


def render_list(addresses: list[str], kbd: bool) -> str:
    return ("# Пароль по SSH - только с этих адресов. Ключи работают с любого. Файл ведёт ssh_access.py.\n"
            "# Правка вручную: дописать адрес через запятую, затем: sshd -t && systemctl reload ssh (или sshd)\n"
            "PasswordAuthentication no\n"
            + ("KbdInteractiveAuthentication no\n" if kbd else "")
            + f"Match Address {','.join(addresses)}\n"
            "    PasswordAuthentication yes\n")


def read_list() -> str | None:
    """Текст файла со списком; файла нет - None."""
    try:
        if not stat.S_ISREG(os.lstat(LIST_FILE).st_mode):
            return ""  # ссылка и прочее: не по шаблону
        with open(LIST_FILE, encoding="utf-8", errors="replace") as f:
            return f.read()
    except FileNotFoundError:
        return None


def write_list(text: str | None) -> None:
    if text is None:
        os.unlink(LIST_FILE)
        return
    tmp = os.path.join(os.path.dirname(LIST_FILE), ".password-whitelist.tmp")  # не *.conf: sshd его не читает
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
            os.fchmod(f.fileno(), 0o644)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, LIST_FILE)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def config_files(path: str = CONFIG) -> tuple[dict[str, list[str]], set[str]]:
    """({файл: строки}, папки) - sshd_config, всё, что он подключает через Include, и папки подключаемого."""
    with open(path, encoding="utf-8", errors="replace") as f:
        files, folders = {path: f.read().splitlines()}, set()
    for line in files[path]:
        include = re.match(r"\s*include[\s=]+(.+)", line, re.I)
        for mask in shlex.split(include[1], comments=True) if include else []:
            mask = os.path.join(SSH_DIR, mask)
            folders.update(glob.glob(os.path.dirname(mask)))
            for name in sorted(glob.glob(mask)):
                if name not in files:
                    inner, inner_folders = config_files(name)
                    files.update(inner)
                    folders |= inner_folders
    return files, folders


def effective(address: str) -> dict[str, str]:
    os.makedirs("/run/sshd", 0o755, exist_ok=True)  # без неё sshd -T не работает, пока служба не запускалась
    rows = run("sshd", "-T", "-C", f"user=root,host=x,addr={address}").splitlines()
    return dict((row.split(" ", 1) + [""])[:2] for row in rows)


def password_open(conf: dict[str, str]) -> bool:
    keyboard = conf.get("kbdinteractiveauthentication") == "yes" and conf.get("usepam") == "yes"
    methods = conf.get("authenticationmethods", "any")
    return (conf["passwordauthentication"] == "yes" or keyboard) \
        and (methods == "any" or "password" in methods or "keyboard-interactive" in methods)


# --- Служба ---

def unit_state(unit: str) -> dict[str, str]:
    rows = run("systemctl", "show", unit, "-p", "LoadState,ActiveState,StateChangeTimestamp").splitlines()
    return dict(row.split("=", 1) for row in rows)


def service() -> str:
    for name in ("ssh", "sshd"):
        if unit_state(f"{name}.service")["LoadState"] == "loaded":
            return name
    raise RuntimeError("служба ssh не найдена")


def loaded() -> bool:
    """
    Действуют ли настройки из файлов: ничего не менялось после последней перезагрузки службы.
    ctime выдаёт файл, подменённый через mv со старым временем, время папки - удалённый.
    """
    state = unit_state(f"{service()}.service")
    if state["ActiveState"] == "inactive":
        return True  # запуск по сокету: служба прочтёт файлы при первом подключении
    files, folders = config_files()
    stats = [os.stat(path) for path in [*files, *folders]]
    # Целые секунды, как в ответе systemctl: своя запись и reload обычно попадают в одну.
    changed = max(int(max(st.st_mtime, st.st_ctime)) for st in stats)
    return changed <= systemd_time(state["StateChangeTimestamp"]).timestamp()


def answers(listen: str) -> bool:
    host, port = listen.rsplit(":", 1)
    host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(host.strip("[]"), host.strip("[]"))
    try:
        with socket.create_connection((host, int(port)), timeout=3) as conn:
            return conn.recv(4) == b"SSH-"
    except OSError:
        return False


def reload_service(command: str = "reload") -> None:
    name = service()
    if unit_state(f"{name}.service")["ActiveState"] != "inactive":
        run("systemctl", command, name)
        time.sleep(1)  # sshd перечитывает настройки уже после ответа systemctl
    rows = run("sshd", "-T", "-C", f"user=root,host=x,addr={STRANGER}").splitlines()
    listen = [row.split(" ", 1)[1] for row in rows if row.startswith("listenaddress ")]
    for _ in range(5):
        if any(answers(address) for address in listen):
            break
        time.sleep(1)
    else:
        raise RuntimeError("SSH не отвечает")
    if unit_state(f"{name}.service")["ActiveState"] != "active":
        raise RuntimeError("служба SSH не активна")


# --- Изменение списка ---

def verify(opened: list[str], closed: list[str]) -> None:
    try:
        run("sshd", "-t")
        wrong = [a for a in opened if not password_open(effective(a))] \
            + [a for a in [*closed, STRANGER] if password_open(effective(a))]
    except Exception as e:
        print(f"Проверка настроек SSH не прошла: {e} {getattr(e, 'stderr', '')}", file=sys.stderr)
        raise Refused("CHECK_FAILED")
    if wrong:
        print(f"Проверка настроек SSH не прошла: не то значение для {', '.join(wrong)}", file=sys.stderr)
        raise Refused("CHECK_FAILED")


def replace_list(old: str | None, new: str, opened: list[str], closed: list[str]) -> None:
    """Записать, проверить, перезагрузить; на любой ошибке вернуть прежний файл."""
    try:
        run("sshd", "-t")
    except Exception as e:
        print(f"Настройки SSH сломаны ещё до изменения: {getattr(e, 'stderr', e)}", file=sys.stderr)
        raise Refused("CHECK_FAILED")
    try:
        write_list(new)
        verify(opened, closed)
        try:
            reload_service()
        except Exception as e:
            print(f"SSH не перезагружен: {e} {getattr(e, 'stderr', '')}", file=sys.stderr)
            raise Refused("RELOAD_FAILED")
    except BaseException as error:
        try:
            if read_list() != old:
                write_list(old)
            run("sshd", "-t")
            reload_service("reload-or-restart")  # служба могла упасть на новых настройках
            print("Возвращён прежний список SSH", file=sys.stderr)
        except Exception as e:
            print(f"ВНИМАНИЕ: прежний список SSH возвращён не до конца, проверьте sshd вручную: {e}", file=sys.stderr)
        if isinstance(error, OSError):
            print(f"Список SSH не записан: {error}", file=sys.stderr)
            raise Refused("CHECK_FAILED")
        raise


def has_outside(addresses: list[str]) -> bool:
    """Есть ли в списке хоть один адрес, кроме петли и адресов самого сервера."""
    own = {ipaddress.ip_network(a) for a in run("hostname", "-I").split()}
    return any(not net.is_loopback and net not in own for net in map(ipaddress.ip_network, addresses))


def manage_state() -> str:
    text = read_list()
    if text is None:
        return "not_configured"
    if parse_list(text) is None:
        return "unrecognized"
    return "on" if loaded() else "not_loaded"


def change(action: str, address: str) -> None:
    if manage_state() != "on":
        raise Refused("MANAGE_UNAVAILABLE")
    text = read_list()
    addresses, kbd = parse_list(text)
    net = ipaddress.ip_network(address)
    present = any(ipaddress.ip_network(a) == net for a in addresses)
    opened, closed = ([address], []) if action == "add" else ([], [address])
    if present == (action == "add"):
        return verify(opened, closed)  # уже так: повтор безвреден
    if action == "add":
        new = [*addresses, address]
        if len(new) > ADDRESS_LIMIT:
            raise Refused("ADDRESS_LIMIT")
    else:
        new = [a for a in addresses if ipaddress.ip_network(a) != net]
        if not has_outside(new):
            raise Refused("LAST_ADDRESS")
    replace_list(text, render_list(new, kbd), opened, closed)


# --- Заявка из контейнера: содержимому не верим ---

def read_request() -> tuple[dict, float] | None:
    """(заявка, возраст в секундах); заявки нет - None, она не годится - пустой словарь."""
    try:
        fd = os.open(REQUEST_FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError:
        return {}, 0
    try:
        st = os.fstat(fd)
        if stat.S_ISDIR(st.st_mode):
            # Содержимое чужой папки от root не удаляем, только сообщаем.
            print(f"Вместо заявки папка {REQUEST_FILE}: удалите её вручную, до этого заявки не принимаются", file=sys.stderr)
            return None
        if not stat.S_ISREG(st.st_mode) or st.st_size > REQUEST_MAX_BYTES:
            return {}, 0
        data = json.loads(os.read(fd, REQUEST_MAX_BYTES))
    except (ValueError, RecursionError):
        return {}, 0
    finally:
        os.close(fd)
    return (data if isinstance(data, dict) else {}), abs(time.time() - st.st_mtime)


def process_request(data: dict, age: float, changes: list[dict]) -> list[dict]:
    """Выполнить заявку и вернуть историю с её результатом."""
    known = {"id": r"[0-9a-f]{32}", "action": r"add|remove", "address": r"[ -~]{1,64}"}
    fields = {k: data[k] if isinstance(data.get(k), str) and re.fullmatch(rule, data[k]) else None
              for k, rule in known.items()}
    if fields["id"] and any(c["id"] == fields["id"] for c in changes):
        return changes  # уже выполнена, но не успела удалиться
    code = None
    try:
        if not fields["id"] or not fields["action"] or not isinstance(data.get("address"), str):
            raise Refused("REQUEST_INVALID")
        if age > REQUEST_TTL_S:
            raise Refused("EXPIRED")
        address = parse_address(data["address"])
        if not address:
            raise Refused("ADDRESS_INVALID")
        fields["address"] = address
        change(fields["action"], address)
    except Refused as e:
        code = str(e)
    except Exception as e:
        print(f"Заявка SSH не выполнена: {type(e).__name__}: {e}", file=sys.stderr)
        code = "CHECK_FAILED"
    print(f"Список SSH: {fields['action']} {fields['address']} - {code or 'применено'}", file=sys.stderr)
    return [{**fields, "at": now().isoformat(), "code": code}, *changes][:CHANGES_LIMIT]


# --- Показ ---

def show(manage: bool) -> dict:
    stranger = effective(STRANGER)
    parsed = parse_list(read_list() or "")
    addresses = parsed[0] if parsed else []
    foreign = any(re.match(r'\s*"?match\b', line, re.I) for path, lines in config_files()[0].items()
                  if not (parsed and path == LIST_FILE) for line in lines)
    # Сеть, вписанную вручную, проверяем по её первому адресу.
    states = {password_open(effective(str(ipaddress.ip_network(a)[0]))) for a in addresses}
    if foreign or len(states) > 1:
        login = "custom"
    elif password_open(stranger):
        login = "all"
    else:
        login = "list" if states == {True} else "none"
    return {"at": now().isoformat(), "root_login": stranger["permitrootlogin"], "password_login": login,
            "addresses": addresses, "loaded": loaded(),
            "manage": manage_state() if manage else "off"}


def tick(out: str, manage: bool) -> None:
    try:
        with open(os.path.join(out, "ssh.json"), encoding="utf-8") as f:
            changes = json.load(f)["changes"]
    except (OSError, ValueError, KeyError):
        changes = []
    request = read_request() if manage else None
    if request:
        changes = process_request(*request, changes)
    try:
        ssh = {**show(manage), "changes": changes}
    except Exception as e:
        print(f"Настройки SSH не собраны: {e} {getattr(e, 'stderr', '')}", file=sys.stderr)
        ssh = None
    # Сначала результат, потом удаление заявки: при сбое между ними она узнаётся по id.
    write_json(out, "ssh.json", {"ssh": ssh, "changes": changes})
    if request:
        try:
            os.unlink(REQUEST_FILE)
        except OSError as e:
            print(f"Заявка SSH не удалена: {e}", file=sys.stderr)


def init(raw: list[str]) -> None:
    addresses = list(dict.fromkeys(parse_address(a) for a in raw))
    if None in addresses:
        sys.exit("Нужен один адрес IPv4 или IPv6 без маски, не 127.0.0.1. Несколько - повторить --address.")
    if len(addresses) > ADDRESS_LIMIT:
        sys.exit(f"Не больше {ADDRESS_LIMIT} адресов.")
    if os.path.lexists(LIST_FILE):
        sys.exit(f"Файл {LIST_FILE} уже есть, ничего не изменено.")
    if not has_outside(addresses):
        sys.exit("Нужен хотя бы один адрес, кроме адресов самого сервера.")
    if not loaded():
        sys.exit("В настройках SSH есть правки, которые ещё не действуют. Сначала: sshd -t && systemctl reload ssh (или sshd).")
    try:
        replace_list(None, render_list(addresses, True), addresses, [])
    except Refused as e:
        sys.exit(f"Не применено, настройки прежние: {e}")
    print("Готово: пароль принимается только с этих адресов, ключи - с любых.\n"
          "Не закрывая эту сессию, проверьте вход в новом окне.")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("command", nargs="?", choices=["init"], help="init - создать список вручную, один раз")
    p.add_argument("--address", action="append", default=[], help="для init: адрес, с которого разрешён пароль")
    p.add_argument("--manage", action="store_true", help="применять заявки из контейнера")
    p.add_argument("--out", default=OUT_DIR, help="папка, которую видит контейнер")
    args = p.parse_args()
    if bool(args.command) != bool(args.address):
        p.error("--address нужен вместе с init")
    # 0600: иначе любой пользователь сервера мог бы занять блокировку и остановить применение.
    with open(os.open(LOCK_FILE, os.O_WRONLY | os.O_CREAT, 0o600), "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit("Уже выполняется другой запуск ssh_access.py.")
        if args.command:
            init(args.address)
        else:
            tick(args.out, args.manage)


if __name__ == "__main__":
    main()
