"""
health_service: метрики сервера, контейнеры и сертификаты для основного сайта владельца.
Без БД и Redis, состояние в одном файле. См. README.md.
"""
import asyncio
import json
import logging
import os
import sys
from contextlib import asynccontextmanager
from datetime import datetime

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

import push
import report
import state

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)

HEALTH_INTERNAL_SECRET = os.getenv("HEALTH_INTERNAL_SECRET", "")
PUBLIC_URL = os.getenv("PUBLIC_URL", "")


# --- Модели ---

class SubscribeIn(BaseModel):
    token: str = Field(description="Одноразовый токен, который выдал владелец")
    url: str = Field(description="Адрес, на который присылать данные. Только https")


class SubscribeOut(BaseModel):
    key: str = Field(description="Постоянный ключ. Показывается один раз")
    interval_s: int = Field(description="Промежуток отправки в секундах")


class Settings(BaseModel):
    interval_s: int = Field(ge=10, le=3600, description="Промежуток отправки в секундах, от 10 до 3600")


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
EX_REPORT = {
    "v": 1, "name": report.PROJECT_NAME, "at": "2026-12-29T10:00:20Z", "uptime_s": 1814400,
    "cpu": {"cores": 8, "load": [0.52, 0.61, 0.58]},
    "memory": {"total_mb": 15990, "available_mb": 6120},
    "swap": {"total_mb": 4095, "used_mb": 310},
    "disk": {"total_gb": 76.4, "used_gb": 57.6, "free_gb": 18.8},
    "containers": EX_CONTAINERS, "certificates": EX_CERTIFICATES,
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
    description="Состояние сервера, контейнеров и сертификатов. Сервис сам присылает данные подписчику "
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
