"""
Состояние подписки: JSON в томе контейнера. Файл читается на каждое обращение, потому что его
меняют и сервер, и команды `python main.py ...` (отдельный процесс); запись - под общей блокировкой.
"""
import fcntl
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from contextlib import contextmanager
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

STATE_DIR = os.getenv("STATE_DIR", "/state")
STATE_FILE = os.path.join(STATE_DIR, "state.json")
TOKEN_TTL_S = 600
DEFAULT_INTERVAL_S = 30


class AlreadySubscribed(Exception):
    pass


class TokenInvalid(Exception):
    pass


class UrlInvalid(Exception):
    pass


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


def _hash(token: str) -> str:
    # replace: в чужом токене бывают символы, которые не кодируются в UTF-8.
    return hashlib.sha256(token.encode(errors="replace")).hexdigest()


def load() -> dict:
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {"token": None, "subscription": None}


def _save(data: dict) -> None:
    tmp = STATE_FILE + ".tmp"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
        json.dump(data, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, STATE_FILE)


@contextmanager
def _edit():
    """Прочитать, изменить, записать под блокировкой. Исключение внутри блока - ничего не записано."""
    with open(os.path.join(STATE_DIR, "lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = load()
        yield data
        _save(data)


def issue_token() -> str:
    """Новый токен гасит прежний неиспользованный."""
    token = secrets.token_urlsafe(32)
    with _edit() as data:
        if data["subscription"]:
            raise AlreadySubscribed
        data["token"] = {"hash": _hash(token), "expires_at": time.time() + TOKEN_TTL_S}
    return token


def subscribe(token: str, url: str, url_ok: bool) -> dict:
    with _edit() as data:
        saved = data["token"]
        if not saved or saved["expires_at"] < time.time() or not same(saved["hash"], _hash(token)):
            raise TokenInvalid
        if not url_ok:
            raise UrlInvalid
        data["token"] = None
        data["subscription"] = {
            "key": secrets.token_urlsafe(32),
            "url": url,
            "interval_s": DEFAULT_INTERVAL_S,
            "subscribed_at": now_iso(),
            "last_request_at": None,
            "last_ok_at": None,
            "last_error": None,
        }
        return data["subscription"]


def update(key: str, **fields) -> bool:
    """Изменить подписку с этим ключом. False - её уже нет (отключили или сменили)."""
    with _edit() as data:
        sub = data["subscription"]
        if not sub or not same(sub["key"], key):
            return False
        sub.update(fields)
        return True


def note(key: str, **fields) -> None:
    """Отметка о запросе или отправке. На заполненном диске не пишется, но мониторинг должен работать."""
    try:
        update(key, **fields)
    except OSError as e:
        logger.warning("Отметка в состоянии не записана: %s", e)


def disconnect() -> None:
    with _edit() as data:
        data["subscription"] = None
