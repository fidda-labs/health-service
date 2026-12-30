"""
health_service: метрики сервера, контейнеры, сертификаты и входы для основного сайта владельца.
Без БД и Redis, состояние в одном файле. См. README.md.
"""
import asyncio
import json
import logging
import os
import sys
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

import push
import report
import ssh_changes
import state
from host_common import parse_address

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)

HEALTH_INTERNAL_SECRET = os.getenv("HEALTH_INTERNAL_SECRET", "")
PUBLIC_URL = os.getenv("PUBLIC_URL", "")
HOST_STALE_AFTER = timedelta(minutes=3)


# --- Модели ---

class SubscribeIn(BaseModel):
    token: str = Field(description="Одноразовый токен, который выдал владелец")
    url: str = Field(description="Адрес, на который присылать данные. Только https")


class SubscribeOut(BaseModel):
    key: str = Field(description="Постоянный ключ. Показывается один раз")
    interval_s: int = Field(description="Промежуток отправки в секундах")


class Settings(BaseModel):
    interval_s: int = Field(ge=10, le=3600, description="Промежуток отправки в секундах, от 10 до 3600")


class SshChangeIn(BaseModel):
    action: Literal["add", "remove"] = Field(description="add - разрешить вход по паролю с адреса, remove - убрать")
    address: str = Field(description="Один адрес IPv4 или IPv6 без маски, кроме 127.0.0.1 и ::1")


class SshChangeOut(BaseModel):
    id: str = Field(description="Номер заявки: по нему искать результат в changes")


class PushError(BaseModel):
    code: str = Field(description="HTTP_STATUS, TIMEOUT, TLS_FAILED, CONNECT_FAILED или SEND_FAILED")
    status: int | None = Field(description="Код ответа приёмника, только для HTTP_STATUS")
    error: str | None = Field(description="Исходный текст ошибки, для TLS_FAILED, CONNECT_FAILED и SEND_FAILED")


class PushState(BaseModel):
    interval_s: int = Field(description="Промежуток отправки в секундах")
    last_ok_at: datetime | None = Field(description="Последняя успешная отправка")
    last_error: PushError | None = Field(description="Ошибка последней отправки; null, если она прошла успешно")


class Status(report.Report):
    push: PushState


class Subscription(PushState):
    subscribed_at: datetime
    url: str
    last_request_at: datetime | None


# --- Примеры для документации ---

# get_openapi выбрасывает None из примеров, поэтому null ставится меткой и возвращается при сборке SCHEMA.
NULL = "<null>"

EX_CONTAINERS = {"at": "2026-12-29T10:00:00Z", "items": [
    {"name": "nginx", "state": "running", "health": "healthy", "status": "Up 14 hours (healthy)"},
    {"name": "web", "state": "running", "health": NULL, "status": "Up 7 days"},
]}
EX_CERTIFICATES = {"at": "2026-12-29T10:00:00Z", "items": [
    {"name": "example.com", "domains": ["example.com", "www.example.com"],
     "not_after": "2027-03-11T04:22:16Z", "days_left": 71},
]}
EX_LOGINS = {"at": "2026-12-29T10:00:00Z", "since": "2026-12-22T10:00:00Z", "truncated": False, "items": [
    {"id": "9f2c4be01d7a5e3386c1f0ab", "at": "2026-12-29T09:41:07Z", "service": "sudo", "user": "root", "by": "deploy",
     "ip": NULL, "method": NULL, "key": NULL},
    {"id": "03d81c6fa94e27b05512cc9e", "at": "2026-12-29T09:40:12Z", "service": "sshd", "user": "deploy", "by": NULL,
     "ip": "203.0.113.10", "method": "publickey", "key": "SHA256:отпечаток-ключа"},
]}
EX_SESSIONS = {"at": "2026-12-29T10:00:00Z", "items": [
    {"id": "118", "user": "deploy", "ip": "203.0.113.10", "service": "sshd", "tty": NULL,
     "since": "2026-12-29T09:40:12Z", "state": "active"},
]}
EX_CHANGE_ID = "5d0c1f7e2b9a4c86a1f3e07d94b2c658"
EX_SSH = {
    "at": "2026-12-29T10:00:00Z", "root_login": "without-password", "password_login": "list",
    "addresses": ["203.0.113.10", "2001:db8::10"], "loaded": True, "manage": "on",
    "changes": [{"id": EX_CHANGE_ID, "action": "add", "address": "2001:db8::10", "at": "2026-12-29T09:30:02Z", "code": NULL}],
}
EX_MESSAGES = {"at": "2026-12-29T10:00:00Z", "since": "2026-12-22T10:00:00Z", "truncated": False, "items": [
    {"id": "c41a09be7d52f6830e9b17d4", "at": "2026-12-29T09:52:30Z", "type": "rebuild", "text": "Новая страница отчётов",
     "done": ["api"], "failed": ["web"]},
    {"id": "77e0d2c85b1f4a96a3c8e015", "at": "2026-12-29T09:50:11Z", "type": "migration", "text": NULL,
     "done": ["042_reports"], "failed": []},
]}
EX_REPORT = {
    "v": 1, "name": report.PROJECT_NAME, "at": "2026-12-29T10:00:20Z", "uptime_s": 1814400,
    "cpu": {"cores": 8, "load": [0.52, 0.61, 0.58]},
    "memory": {"total_mb": 15990, "available_mb": 6120},
    "swap": {"total_mb": 4095, "used_mb": 310},
    "disk": {"total_gb": 76.4, "used_gb": 57.6, "free_gb": 18.8},
    "containers": EX_CONTAINERS, "certificates": EX_CERTIFICATES,
    "logins": EX_LOGINS, "sessions": EX_SESSIONS, "ssh": EX_SSH, "messages": EX_MESSAGES,
}
EX_PUSH = {"interval_s": 30, "last_ok_at": "2026-12-29T09:59:50Z",
           "last_error": {"code": "HTTP_STATUS", "status": 500, "error": NULL}}


def _example(description: str, value) -> dict:
    return {"description": description, "content": {"application/json": {"example": value}}}


def _body(value) -> dict:
    return {"requestBody": {"content": {"application/json": {"example": value}}}}


R401 = {401: _example("Ключ не передан, неверный или подписка отключена", {"detail": {"code": "KEY_INVALID"}})}
REQUEST_INVALID = {"detail": {"code": "REQUEST_INVALID"}}


# --- Доступ ---

bearer = HTTPBearer(auto_error=False, scheme_name="Bearer",
                    description="Ключ, полученный при подписке: Authorization: Bearer <key>")


def _key_invalid() -> HTTPException:
    return HTTPException(401, {"code": "KEY_INVALID"}, headers={"WWW-Authenticate": "Bearer"})


def subscriber(cred: HTTPAuthorizationCredentials | None = Depends(bearer)) -> dict:
    sub = state.load()["subscription"]
    if not sub or not cred or not state.same(cred.credentials, sub["key"]):
        raise _key_invalid()
    state.note(sub["key"], last_request_at=state.now_iso())
    return sub


def internal_only(x_internal_secret: str = Header("")) -> None:
    if not HEALTH_INTERNAL_SECRET or not state.same(x_internal_secret, HEALTH_INTERNAL_SECRET):
        raise HTTPException(403, "Forbidden")


# --- Внешние ручки ---

external = APIRouter(prefix="/monitoring")


@external.post(
    "/subscribe", response_model=SubscribeOut, summary="Подписаться",
    description="Меняет одноразовый токен на постоянный ключ и включает отправку данных на указанный адрес. "
                "Единственная ручка, которая вызывается без ключа. "
                "Токен живёт 10 минут и срабатывает один раз. Подписчик может быть только один. "
                "Первая отправка придёт через один промежуток после подписки.",
    openapi_extra=_body({"token": "одноразовый-токен", "url": "https://example.com/api/monitoring/ingest"}),
    responses={
        200: _example("Подписка создана", {"key": "постоянный-ключ", "interval_s": 30}),
        400: _example("Адрес не подходит: нужен https без логина и пароля. Токен остаётся действующим",
                      {"detail": {"code": "URL_INVALID"}}),
        401: _example("Токен неверный, истёк или уже использован", {"detail": {"code": "TOKEN_INVALID"}}),
        422: _example("Тело не JSON, нет token или url либо это не строки", REQUEST_INVALID),
    },
)
def subscribe(data: SubscribeIn):
    try:
        return state.subscribe(data.token, data.url, push.url_ok(data.url))
    except state.TokenInvalid:
        raise HTTPException(401, {"code": "TOKEN_INVALID"})
    except state.UrlInvalid:
        raise HTTPException(400, {"code": "URL_INVALID"})


@external.get(
    "/status", response_model=Status, summary="Полное состояние",
    description="То же, что приходит в отправке, плюс раздел push о самой отправке.",
    responses={200: _example("Состояние сервера", {**EX_REPORT, "push": EX_PUSH}), **R401},
)
def get_status(sub: dict = Depends(subscriber)):
    return {**report.build(), "push": sub}


@external.get(
    "/containers", response_model=report.Containers | None, summary="Контейнеры",
    description="Все контейнеры сервера, включая остановленные. Обновляется раз в минуту, "
                "время сбора в поле at. Если данных сбора нет, ответ null.",
    responses={200: _example("Список контейнеров", EX_CONTAINERS), **R401},
    dependencies=[Depends(subscriber)],
)
def get_containers():
    return report.containers()


@external.get(
    "/certificates", response_model=report.Certificates | None, summary="Сертификаты",
    description="Сертификаты сервера и сроки их действия. Обновляется раз в минуту, "
                "время сбора в поле at. Если данных сбора нет, ответ null.",
    responses={200: _example("Список сертификатов", EX_CERTIFICATES), **R401},
    dependencies=[Depends(subscriber)],
)
def get_certificates():
    return report.certificates()


@external.get(
    "/logins", response_model=report.Logins | None, summary="Входы на сервер",
    description="Успешные входы за 7 дней: по SSH, с консоли и переход пользователя в root через su и sudo. "
                "Обновляется раз в минуту. Если сбор входов выключен, ответ null.",
    responses={200: _example("Список входов", EX_LOGINS), **R401},
    dependencies=[Depends(subscriber)],
)
def get_logins():
    return report.logins()


@external.get(
    "/sessions", response_model=report.Sessions | None, summary="Кто на сервере сейчас",
    description="Открытые сессии. Обновляется раз в минуту. Если сбор входов выключен, ответ null.",
    responses={200: _example("Список сессий", EX_SESSIONS), **R401},
    dependencies=[Depends(subscriber)],
)
def get_sessions():
    return report.sessions()


@external.get(
    "/ssh", response_model=report.Ssh | None, summary="Вход по SSH",
    description="Как настроен вход по SSH, список адресов для входа по паролю и результаты заявок на его изменение. "
                "Обновляется раз в минуту. Если показ SSH выключен, ответ null.",
    responses={200: _example("Настройки входа", EX_SSH), **R401},
    dependencies=[Depends(subscriber)],
)
def get_ssh():
    return report.ssh()


@external.get(
    "/messages", response_model=report.Messages | None, summary="Служебные сообщения",
    description="Что сервер сообщил о себе за 7 дней: пересборки, миграции и другое. Обновляется раз в минуту. "
                "Сообщений не было - пустой список, сбор не удался - ответ null.",
    responses={200: _example("Список сообщений", EX_MESSAGES), **R401},
    dependencies=[Depends(subscriber)],
)
def get_messages():
    return report.messages()


@external.post(
    "/ssh/changes", response_model=SshChangeOut, status_code=202, summary="Изменить список адресов SSH",
    description="Добавляет или удаляет один адрес, с которого разрешён вход по паролю. Ответ 202 значит, что заявка "
                "принята; сервер применяет её в течение минуты. Результат - в changes у GET /monitoring/ssh и в отправке, "
                "запись с тем же id. Добавить имеющийся адрес или удалить отсутствующий - не ошибка.",
    openapi_extra=_body({"action": "add", "address": "203.0.113.10"}),
    responses={
        202: _example("Заявка принята", {"id": EX_CHANGE_ID}),
        400: _example("Нужен один адрес IPv4 или IPv6: без маски и не адрес самой машины вроде 127.0.0.1",
                      {"detail": {"code": "ADDRESS_INVALID"}}),
        **R401,
        409: {"description": "MANAGE_UNAVAILABLE - список менять нельзя, причина в manage (значения - в описании раздела ssh). "
                             "CHANGE_PENDING - предыдущая заявка ещё не обработана, повторить через минуту",
              "content": {"application/json": {"example": {"detail": {"code": "MANAGE_UNAVAILABLE", "manage": "off"}}}}},
        422: _example("Тело не JSON, action не add и не remove либо нет address", REQUEST_INVALID),
        503: _example("Нет свежих данных о SSH с сервера: сбор выключен, не удался или не запускался больше 3 минут",
                      {"detail": {"code": "HOST_STALE"}}),
    },
    dependencies=[Depends(subscriber)],
)
def change_ssh(data: SshChangeIn):
    address = parse_address(data.address)
    if not address:
        raise HTTPException(400, {"code": "ADDRESS_INVALID"})
    ssh = report.ssh()
    if not ssh or datetime.now(timezone.utc) - ssh.at > HOST_STALE_AFTER:
        raise HTTPException(503, {"code": "HOST_STALE"})
    if ssh.manage != "on":
        raise HTTPException(409, {"code": "MANAGE_UNAVAILABLE", "manage": ssh.manage})
    try:
        return {"id": ssh_changes.request(data.action, address)}
    except ssh_changes.Pending:
        raise HTTPException(409, {"code": "CHANGE_PENDING"})
    except OSError as e:
        logger.error("Заявка SSH не записана: %s", e)
        raise HTTPException(409, {"code": "MANAGE_UNAVAILABLE", "manage": "not_configured"})


@external.patch(
    "/settings", response_model=Settings, summary="Изменить промежуток отправки",
    description="Новый промежуток действует сразу.",
    openapi_extra=_body({"interval_s": 60}),
    responses={200: _example("Промежуток изменён", {"interval_s": 60}), **R401,
               422: _example("Тело не JSON или interval_s не целое число от 10 до 3600", REQUEST_INVALID)},
)
def patch_settings(data: Settings, sub: dict = Depends(subscriber)):
    if not state.update(sub["key"], interval_s=data.interval_s):
        raise _key_invalid()
    return data


@external.get(
    "/schema", summary="Описание ручек",
    description="Этот документ в формате OpenAPI.",
    responses={200: {"description": "Документ OpenAPI"}, **R401},
    dependencies=[Depends(subscriber)],
)
def get_schema() -> dict:
    return SCHEMA


# --- Отправка: только описание для документации, сама отправка в push.py ---

webhooks = APIRouter()


@webhooks.post(
    "report", summary="Отправка данных",
    description="Этот запрос делает сервис мониторинга на адрес, указанный при подписке, раз в заданный "
                "промежуток. В заголовке Authorization приходит тот же ключ, что выдан при подписке: "
                "по нему приёмник проверяет отправителя. Успехом считается любой ответ 2xx за 5 секунд, "
                "тело ответа не читается, по перенаправлениям сервис не ходит. Неудачная отправка "
                "не повторяется, следующая придёт со свежими данными.",
    openapi_extra=_body(EX_REPORT),
    responses={200: {"description": "Данные приняты, подойдёт любой код 2xx"},
               422: {"description": "Любой другой код считается неудачей и виден в push.last_error"}},
    dependencies=[Depends(bearer)],
)
def report_webhook(data: report.Report):
    pass


SCHEMA = json.loads(json.dumps(get_openapi(
    title="Мониторинг", version="1", routes=external.routes, webhooks=webhooks.routes,
    description="Состояние сервера, контейнеров, сертификатов и входов. Сервис сам присылает данные подписчику "
                "и отвечает на запросы. Время везде в UTC.",
    servers=[{"url": PUBLIC_URL}] if PUBLIC_URL else None,
)).replace(json.dumps(NULL), "null"))


# --- Внутренние ручки: для своей админки ---

internal = APIRouter(prefix="/internal", dependencies=[Depends(internal_only)])


@internal.post("/token")
def create_token():
    try:
        token = state.issue_token()
    except state.AlreadySubscribed:
        raise HTTPException(409, {"code": "ALREADY_SUBSCRIBED"})
    return {"token": token, "expires_in": state.TOKEN_TTL_S, "url": PUBLIC_URL}


@internal.get("/subscription", response_model=Subscription | None)
def get_subscription():
    return state.load()["subscription"]


@internal.delete("/subscription", status_code=204)
def delete_subscription():
    state.disconnect()


@internal.get("/schema")
def get_internal_schema() -> dict:
    return SCHEMA


# --- Приложение ---

@asynccontextmanager
async def lifespan(_: FastAPI):
    task = asyncio.create_task(push.loop())
    yield
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.include_router(external)
app.include_router(internal)


@app.exception_handler(RequestValidationError)
def request_invalid(*_):
    # Стандартный ответ повторяет присланное тело и падает на том, что не кодируется в JSON.
    return JSONResponse(REQUEST_INVALID, 422)


@app.get("/health")
def health():
    return {"status": "healthy"}


def cli(command: str) -> None:
    if command == "token":
        try:
            token = state.issue_token()
        except state.AlreadySubscribed:
            sys.exit("Подписчик уже есть. Сначала: python main.py disconnect")
        print(f"Адрес: {PUBLIC_URL}\nТокен: {token}\nДействует {state.TOKEN_TTL_S // 60} минут, один раз.")
    elif command == "status":
        sub = state.load()["subscription"]
        print(json.dumps(sub and {k: v for k, v in sub.items() if k != "key"}, ensure_ascii=False, indent=2))
    elif command == "disconnect":
        state.disconnect()
        print("Подписчик отключён.")
    else:
        sys.exit("Команды: token, status, disconnect")


if __name__ == "__main__":
    cli(sys.argv[1] if len(sys.argv) > 1 else "")
