"""Что отдаём: метрики хоста и файл сбора (collect.py). Модели здесь же - из них строится документация."""
import json
import os
import shutil
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field

PROJECT_NAME = os.getenv("PROJECT_NAME", "project")
COLLECT_DIR = os.getenv("COLLECT_DIR", "/collect")
COLLECT_FILE = os.path.join(COLLECT_DIR, "collected.json")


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


def _collected(name: str, model: type[BaseModel]):
    """Раздел файла сбора; нет файла или он испорчен - None."""
    try:
        with open(COLLECT_FILE, "rb") as f:
            return model.model_validate(json.load(f)[name])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def containers() -> Containers | None:
    return _collected("containers", Containers)


def certificates() -> Certificates | None:
    return _collected("certificates", Certificates)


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
    ).model_dump(mode="json")
