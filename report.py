"""Что отдаём: метрики хоста и файлы сбора (collect.py, ssh_access.py). Модели здесь же - из них строится документация."""
import json
import os
import shutil
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field

PROJECT_NAME = os.getenv("PROJECT_NAME", "project")
COLLECT_DIR = os.getenv("COLLECT_DIR", "/collect")


class Container(BaseModel):
    name: str = Field(description="Имя контейнера")
    state: str = Field(description="Состояние из docker: running, exited, restarting, paused и другие")
    health: str | None = Field(description="healthy, unhealthy или starting; null, если у контейнера нет проверки или он не запущен")
    status: str = Field(description="Строка статуса из docker")


class Containers(BaseModel):
    at: datetime = Field(description="Когда собран список")
    items: list[Container]


class Certificate(BaseModel):
    name: str = Field(description="Имя сертификата")
    domains: list[str] = Field(description="Домены из сертификата")
    not_after: datetime | None = Field(description="Действует до; null, если файл не прочитался")
    days_left: int | None = Field(description="Полных дней до окончания на момент сбора, у истёкшего отрицательное; null, если файл не прочитался")


class Certificates(BaseModel):
    at: datetime = Field(description="Когда собран список")
    items: list[Certificate]


class Login(BaseModel):
    id: str = Field(description="Постоянный номер записи: по нему принимающий сайт отличает новые входы")
    at: datetime = Field(description="Когда вошли")
    service: Literal["sshd", "login", "su", "sudo"] = Field(description="sshd - по сети, login - консоль сервера, su и sudo - пользователь стал root")
    user: str = Field(description="Под кем вошли; для su и sudo всегда root")
    by: str | None = Field(description="Кто стал root, только для su и sudo")
    ip: str | None = Field(description="Адрес, только для sshd")
    method: str | None = Field(description="Способ входа, только для sshd: password, publickey, keyboard-interactive/pam и другие")
    key: str | None = Field(description="Отпечаток ключа SHA256 при входе по ключу")


class Logins(BaseModel):
    at: datetime = Field(description="Когда собран список")
    since: datetime = Field(description="С какого времени собраны входы: последние 7 дней")
    truncated: bool = Field(description="true - записей за это время больше 200: показаны последние, sshd и login в первую очередь")
    items: list[Login] = Field(description="Успешные входы, новые первыми")


class Session(BaseModel):
    id: str = Field(description="Номер сессии в системе; после перезагрузки сервера повторяется")
    user: str
    ip: str | None = Field(description="Адрес, если вход по сети")
    service: str | None = Field(description="Через что открыта: sshd, login и другие")
    tty: str | None = Field(description="Терминал, если есть")
    since: datetime = Field(description="Когда открыта")
    state: str = Field(description="Состояние из systemd: active, online или closing (вход закрыт, но процессы остались)")


class Sessions(BaseModel):
    at: datetime = Field(description="Когда собран список")
    items: list[Session]


class Message(BaseModel):
    id: str = Field(description="Постоянный номер записи: по нему принимающий сайт отличает новые сообщения")
    at: datetime = Field(description="Когда отправлено")
    type: str = Field(description="Что произошло, например rebuild - пересборка, migration - миграция базы. Список открытый: "
                                  "незнакомый тип показывать как есть")
    text: str | None = Field(description="Короткий заголовок, до 300 знаков")
    done: list[str] = Field(description="Что получилось, имена")
    failed: list[str] = Field(description="Что не получилось, имена")


class Messages(BaseModel):
    at: datetime = Field(description="Когда собран список")
    since: datetime = Field(description="С какого времени собраны сообщения: последние 7 дней")
    truncated: bool = Field(description="true - показаны только последние: сообщений больше 200 или вместе они больше 100 КБ")
    items: list[Message] = Field(description="Сообщения, новые первыми")


class SshChange(BaseModel):
    id: str | None = Field(description="Номер из ответа на заявку; null, если заявка не прочиталась")
    action: Literal["add", "remove"] | None
    address: str | None
    at: datetime = Field(description="Когда обработана")
    code: Literal["ADDRESS_INVALID", "ADDRESS_LIMIT", "LAST_ADDRESS", "REQUEST_INVALID", "EXPIRED",
                  "MANAGE_UNAVAILABLE", "CHECK_FAILED", "RELOAD_FAILED"] | None = Field(description=(
        "null - применено, иначе заявка не выполнена. Какой список на сервере на самом деле, смотреть в addresses "
        "и loaded. ADDRESS_INVALID - адрес не подходит; ADDRESS_LIMIT - в списке уже 20; "
        "LAST_ADDRESS - последний адрес удалить нельзя; REQUEST_INVALID - заявка испорчена; EXPIRED - заявке больше "
        "5 минут; MANAGE_UNAVAILABLE - управление недоступно, причина в поле manage; CHECK_FAILED - настройки "
        "не прошли проверку, в том числе при удалении адреса, который входит в сеть, вписанную в список вручную: "
        "пароль с него всё равно принимался бы; RELOAD_FAILED - SSH не принял новые настройки"))


class Ssh(BaseModel):
    at: datetime = Field(description="Когда проверены настройки")
    root_login: str = Field(description="PermitRootLogin, как его показывает sshd: yes, no, without-password, forced-commands-only")
    password_login: Literal["all", "none", "list", "custom"] = Field(description=(
        "Откуда принимается пароль: all - отовсюду, none - ниоткуда, list - только с адресов addresses, "
        "custom - есть другие условия, коротко не описать"))
    addresses: list[str] = Field(description="Адреса, с которых разрешён вход по паролю. Входа по ключу список не касается")
    loaded: bool = Field(description=(
        "true - root_login, password_login и addresses действуют. false - файлы настроек менялись после последней "
        "перезагрузки SSH: показано то, что в файлах, а действовать может прежнее"))
    manage: Literal["on", "off", "not_configured", "unrecognized", "not_loaded"] = Field(description=(
        "Можно ли менять список: on - да; off - выключено на сервере; not_configured - список на сервере не создан; "
        "unrecognized - файл списка изменён вручную не по шаблону; not_loaded - loaded равно false"))
    changes: list[SshChange] = Field(description="Последние 20 обработанных заявок, новые первыми")


class Cpu(BaseModel):
    cores: int = Field(description="Число ядер")
    load: list[float] = Field(description="Средняя нагрузка за 1, 5 и 15 минут")


class Memory(BaseModel):
    total_mb: int
    available_mb: int = Field(description="Доступно программам с учётом кэша, который система может освободить")


class Swap(BaseModel):
    total_mb: int
    used_mb: int


class Disk(BaseModel):
    total_gb: float
    used_gb: float
    free_gb: float


class Report(BaseModel):
    v: Literal[1] = Field(description="Версия формата")
    name: str = Field(description="Имя проекта")
    at: datetime = Field(description="Когда сняты метрики")
    uptime_s: int = Field(description="Сколько секунд работает сервер")
    cpu: Cpu
    memory: Memory
    swap: Swap
    disk: Disk
    containers: Containers | None = Field(description="null, если данных сбора нет")
    certificates: Certificates | None = Field(description="null, если данных сбора нет")
    logins: Logins | None = Field(description="null, если сбор входов выключен или не удался")
    sessions: Sessions | None = Field(description="Кто на сервере сейчас; null, если сбор входов выключен или не удался")
    ssh: Ssh | None = Field(description="null, если показ SSH выключен или не удался")
    messages: Messages | None = Field(description="Служебные сообщения сервера; null, если сбор не удался")


def _collected(name: str, model: type[BaseModel], file: str = "collected.json"):
    """Раздел файла сбора; нет файла или он испорчен - None."""
    try:
        with open(os.path.join(COLLECT_DIR, file), "rb") as f:
            return model.model_validate(json.load(f)[name])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def containers() -> Containers | None:
    return _collected("containers", Containers)


def certificates() -> Certificates | None:
    return _collected("certificates", Certificates)


def logins() -> Logins | None:
    return _collected("logins", Logins)


def sessions() -> Sessions | None:
    return _collected("sessions", Sessions)


def ssh() -> Ssh | None:
    return _collected("ssh", Ssh, "ssh.json")


def messages() -> Messages | None:
    return _collected("messages", Messages)


def _meminfo_mb() -> dict[str, int]:
    with open("/proc/meminfo") as f:
        rows = (line.split() for line in f)
        return {row[0].rstrip(":"): int(row[1]) // 1024 for row in rows}


def build() -> dict:
    """/proc в контейнере показывает хост; диск - тот, где лежит папка сбора (она смонтирована с хоста)."""
    with open("/proc/uptime") as f:
        uptime_s = int(float(f.read().split()[0]))
    mem = _meminfo_mb()
    disk = shutil.disk_usage(COLLECT_DIR if os.path.isdir(COLLECT_DIR) else "/")
    return Report(
        v=1,
        name=PROJECT_NAME,
        at=datetime.now(timezone.utc).replace(microsecond=0),
        uptime_s=uptime_s,
        cpu=Cpu(cores=os.cpu_count() or 1, load=[round(x, 2) for x in os.getloadavg()]),
        memory=Memory(total_mb=mem["MemTotal"], available_mb=mem["MemAvailable"]),
        swap=Swap(total_mb=mem["SwapTotal"], used_mb=mem["SwapTotal"] - mem["SwapFree"]),
        disk=Disk(**{f"{k}_gb": round(getattr(disk, k) / 1024 ** 3, 1) for k in ("total", "used", "free")}),
        containers=containers(),
        certificates=certificates(),
        logins=logins(),
        sessions=sessions(),
        ssh=ssh(),
        messages=messages(),
    ).model_dump(mode="json")
