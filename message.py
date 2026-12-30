#!/usr/bin/env python3
"""
Служебное сообщение основному сайту: health-message ТИП [--text "..."] [--done имя ...] [--failed имя ...]
Пишет строку в журнал сервера, оттуда её забирает collect.py. Запускать от root: чужие записи не берутся.
Только имена и короткий заголовок, без вывода команд: там бывают секреты.
"""
import argparse
import json
import os
import re
import sys
import syslog

TEXT_MAX = 300
NAME_MAX = 100
NAMES_LIMIT = 100


def clean(text: str, limit: int) -> str:
    """Одна строка без управляющих символов; длинное обрезается: сообщение важнее полного текста."""
    text = " ".join("".join(c if c.isprintable() else " " for c in text).split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def names(raw: list[str]) -> list[str]:
    items = [name for name in (clean(r, NAME_MAX) for r in raw) if name]
    if len(items) > NAMES_LIMIT:
        items = [*items[:NAMES_LIMIT - 1], f"и ещё {len(items) - NAMES_LIMIT + 1}"]
    return items


def main() -> None:
    p = argparse.ArgumentParser(prog="health-message", description="Служебное сообщение основному сайту")
    p.add_argument("type", help="что произошло: латиница, цифры и _, до 32 знаков, например rebuild или backup")
    p.add_argument("--text", default="", help=f"короткий заголовок, до {TEXT_MAX} знаков")
    p.add_argument("--done", nargs="*", default=[], metavar="ИМЯ", help="что получилось")
    p.add_argument("--failed", nargs="*", default=[], metavar="ИМЯ", help="что не получилось")
    args = p.parse_args()
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", args.type):
        p.error("тип: латинские строчные буквы, цифры и _, до 32 знаков, первая - буква")
    if os.geteuid() != 0:
        sys.exit("health-message: нужен root")
    syslog.openlog("health_message")
    syslog.syslog(json.dumps({"type": args.type, "text": clean(args.text, TEXT_MAX) or None,
                              "done": names(args.done), "failed": names(args.failed)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
