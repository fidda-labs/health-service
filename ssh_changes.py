"""Заявка на изменение списка SSH: файл в общей с хостом папке. Применяет её ssh_access.py на хосте."""
import json
import os
import secrets

REQUESTS_DIR = os.getenv("REQUESTS_DIR", "/requests")


class Pending(Exception):
    pass


def request(action: str, address: str) -> str:
    """Возвращает id заявки. Папки нет или в неё нельзя писать - OSError."""
    change_id = secrets.token_hex(16)
    tmp = os.path.join(REQUESTS_DIR, f".{change_id}.tmp")
    try:
        with open(tmp, "x", encoding="utf-8") as f:
            json.dump({"id": change_id, "action": action, "address": address}, f)
        # link, а не replace: занятое имя - отказ, и хост никогда не видит недописанный файл.
        os.link(tmp, os.path.join(REQUESTS_DIR, "request.json"))
    except FileExistsError:
        raise Pending
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return change_id
