"""Отправка подписчику раз в interval_s. Без повторов и накопления."""
import asyncio
import logging
import time
from datetime import datetime, timezone

import httpx

import report
import state

logger = logging.getLogger(__name__)

TIMEOUT_S = 5


def url_ok(url: str) -> bool:
    try:
        parsed = httpx.URL(url)
    except (httpx.InvalidURL, ValueError):
        return False
    # Логин в адресе httpx подставил бы в Authorization вместо ключа.
    return parsed.scheme == "https" and bool(parsed.host) and not parsed.userinfo


def _error(code: str, status: int | None = None, error: str | None = None) -> dict:
    return {"code": code, "status": status, "error": error}


async def _send(client: httpx.AsyncClient, sub: dict) -> dict | None:
    try:
        body = await asyncio.to_thread(report.build)
        async with asyncio.timeout(TIMEOUT_S):
            async with client.stream("POST", sub["url"], json=body,
                                     headers={"Authorization": f"Bearer {sub['key']}"}) as resp:
                if resp.is_success:
                    return None
                return _error("HTTP_STATUS", status=resp.status_code)
    except (TimeoutError, httpx.TimeoutException):
        return _error("TIMEOUT")
    except httpx.ConnectError as e:
        text = str(e)[:200]
        return _error("TLS_FAILED" if "[SSL" in text else "CONNECT_FAILED", error=text)
    except Exception as e:
        return _error("SEND_FAILED", error=f"{type(e).__name__}: {e}"[:200])


def _waited_s(sub: dict, last: float | None) -> float:
    if last is not None:
        return time.monotonic() - last
    # Первая отправка - через промежуток после подписки: к ней сайт уже сохранит ключ из ответа.
    return (datetime.now(timezone.utc) - datetime.fromisoformat(sub["subscribed_at"])).total_seconds()


async def loop() -> None:
    key = last = logged = None
    # trust_env=False: прокси и .netrc из окружения не должны подменять маршрут и Authorization.
    async with httpx.AsyncClient(timeout=TIMEOUT_S, trust_env=False, follow_redirects=False) as client:
        while True:
            # Раз в секунду смотрим состояние: смена промежутка и отключение действуют сразу.
            await asyncio.sleep(1)
            try:
                sub = state.load()["subscription"]
                if (sub and sub["key"]) != key:
                    key, last, logged = sub and sub["key"], None, None
                    logger.info("Подписчик есть, отправка включена" if sub else "Подписчика нет, отправка выключена")
                if not sub or _waited_s(sub, last) < sub["interval_s"]:
                    continue
                last = time.monotonic()
                error = await _send(client, sub)
                fields = {"last_error": error}
                if error is None:
                    fields["last_ok_at"] = state.now_iso()
                await asyncio.to_thread(state.note, key, **fields)
                result = (error["code"], error["status"]) if error else "ok"
                if result != logged:
                    logged = result
                    logger.info("Отправка: %s", error or "успешно")
            except Exception:
                logger.exception("Сбой цикла отправки")
                await asyncio.sleep(30)
