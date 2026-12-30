# Контракт для принимающего сайта

Что присылает health-service и какие у него ручки. Установка самого сервиса - в [README](README.md). То же в формате OpenAPI отдаёт `GET /monitoring/schema`.

## Правила приёма

- Проверять `Authorization: Bearer <key>`: это ключ, полученный при подписке. У каждого сервера свой, по нему видно, кто прислал.
- Отвечать 2xx за 5 секунд. Неудачная отправка не повторяется, следующая придёт со свежими данными.
- `logins` и `messages` копить у себя по `id` в пределах одного сервера: в каждой отправке приходят последние 7 дней, повторы - норма. Остальные разделы заменять целиком.
- Любой раздел может быть `null`: данных сбора нет. Это не то же самое, что пустой `items`.
- Незнакомые поля не должны ломать приём: новые добавляются без смены `v`. Незнакомый `type` сообщения показывать как есть.
- Принимать тело до 256 КБ. Время везде в UTC.

## Отправка на сайт

### POST на адрес, указанный при подписке

Отправка данных

Этот запрос делает сервис мониторинга на адрес, указанный при подписке, раз в заданный промежуток. В заголовке Authorization приходит тот же ключ, что выдан при подписке: по нему приёмник проверяет отправителя. Успехом считается любой ответ 2xx за 5 секунд, тело ответа не читается, по перенаправлениям сервис не ходит. Неудачная отправка не повторяется, следующая придёт со свежими данными.

**Тело запроса**

| Поле | Тип | Описание |
|---|---|---|
| `v` | 1 | Версия формата |
| `name` | string | Имя проекта |
| `at` | string (date-time) | Когда сняты метрики |
| `uptime_s` | integer | Сколько секунд работает сервер |
| `cpu` | object |  |
| `cpu.cores` | integer | Число ядер |
| `cpu.load` | number[] | Средняя нагрузка за 1, 5 и 15 минут |
| `memory` | object |  |
| `memory.total_mb` | integer |  |
| `memory.available_mb` | integer | Доступно программам с учётом кэша, который система может освободить |
| `swap` | object |  |
| `swap.total_mb` | integer |  |
| `swap.used_mb` | integer |  |
| `disk` | object |  |
| `disk.total_gb` | number |  |
| `disk.used_gb` | number |  |
| `disk.free_gb` | number |  |
| `containers` | object \| null | null, если данных сбора нет |
| `containers.at` | string (date-time) | Когда собран список |
| `containers.items` | object[] |  |
| `containers.items[].name` | string | Имя контейнера |
| `containers.items[].state` | string | Состояние из docker: running, exited, restarting, paused и другие |
| `containers.items[].health` | string \| null | healthy, unhealthy или starting; null, если у контейнера нет проверки или он не запущен |
| `containers.items[].status` | string | Строка статуса из docker |
| `certificates` | object \| null | null, если данных сбора нет |
| `certificates.at` | string (date-time) | Когда собран список |
| `certificates.items` | object[] |  |
| `certificates.items[].name` | string | Имя сертификата |
| `certificates.items[].domains` | string[] | Домены из сертификата |
| `certificates.items[].not_after` | string (date-time) \| null | Действует до; null, если файл не прочитался |
| `certificates.items[].days_left` | integer \| null | Полных дней до окончания на момент сбора, у истёкшего отрицательное; null, если файл не прочитался |
| `logins` | object \| null | null, если сбор входов выключен или не удался |
| `logins.at` | string (date-time) | Когда собран список |
| `logins.since` | string (date-time) | С какого времени собраны входы: последние 7 дней |
| `logins.truncated` | boolean | true - записей за это время больше 200: показаны последние, sshd и login в первую очередь |
| `logins.items` | object[] | Успешные входы, новые первыми |
| `logins.items[].id` | string | Постоянный номер записи: по нему принимающий сайт отличает новые входы |
| `logins.items[].at` | string (date-time) | Когда вошли |
| `logins.items[].service` | "sshd" \| "login" \| "su" \| "sudo" | sshd - по сети, login - консоль сервера, su и sudo - пользователь стал root |
| `logins.items[].user` | string | Под кем вошли; для su и sudo всегда root |
| `logins.items[].by` | string \| null | Кто стал root, только для su и sudo |
| `logins.items[].ip` | string \| null | Адрес, только для sshd |
| `logins.items[].method` | string \| null | Способ входа, только для sshd: password, publickey, keyboard-interactive/pam и другие |
| `logins.items[].key` | string \| null | Отпечаток ключа SHA256 при входе по ключу |
| `sessions` | object \| null | Кто на сервере сейчас; null, если сбор входов выключен или не удался |
| `sessions.at` | string (date-time) | Когда собран список |
| `sessions.items` | object[] |  |
| `sessions.items[].id` | string | Номер сессии в системе; после перезагрузки сервера повторяется |
| `sessions.items[].user` | string |  |
| `sessions.items[].ip` | string \| null | Адрес, если вход по сети |
| `sessions.items[].service` | string \| null | Через что открыта: sshd, login и другие |
| `sessions.items[].tty` | string \| null | Терминал, если есть |
| `sessions.items[].since` | string (date-time) | Когда открыта |
| `sessions.items[].state` | string | Состояние из systemd: active, online или closing (вход закрыт, но процессы остались) |
| `ssh` | object \| null | null, если показ SSH выключен или не удался |
| `ssh.at` | string (date-time) | Когда проверены настройки |
| `ssh.root_login` | string | PermitRootLogin, как его показывает sshd: yes, no, without-password, forced-commands-only |
| `ssh.password_login` | "all" \| "none" \| "list" \| "custom" | Откуда принимается пароль: all - отовсюду, none - ниоткуда, list - только с адресов addresses, custom - есть другие условия, коротко не описать |
| `ssh.addresses` | string[] | Адреса, с которых разрешён вход по паролю. Входа по ключу список не касается |
| `ssh.loaded` | boolean | true - root_login, password_login и addresses действуют. false - файлы настроек менялись после последней перезагрузки SSH: показано то, что в файлах, а действовать может прежнее |
| `ssh.manage` | "on" \| "off" \| "not_configured" \| "unrecognized" \| "not_loaded" | Можно ли менять список: on - да; off - выключено на сервере; not_configured - список на сервере не создан; unrecognized - файл списка изменён вручную не по шаблону; not_loaded - loaded равно false |
| `ssh.changes` | object[] | Последние 20 обработанных заявок, новые первыми |
| `ssh.changes[].id` | string \| null | Номер из ответа на заявку; null, если заявка не прочиталась |
| `ssh.changes[].action` | "add" \| "remove" \| null |  |
| `ssh.changes[].address` | string \| null |  |
| `ssh.changes[].at` | string (date-time) | Когда обработана |
| `ssh.changes[].code` | "ADDRESS_INVALID" \| "ADDRESS_LIMIT" \| "LAST_ADDRESS" \| "REQUEST_INVALID" \| "EXPIRED" \| "MANAGE_UNAVAILABLE" \| "CHECK_FAILED" \| "RELOAD_FAILED" \| null | null - применено, иначе заявка не выполнена. Какой список на сервере на самом деле, смотреть в addresses и loaded. ADDRESS_INVALID - адрес не подходит; ADDRESS_LIMIT - в списке уже 20; LAST_ADDRESS - последний адрес удалить нельзя; REQUEST_INVALID - заявка испорчена; EXPIRED - заявке больше 5 минут; MANAGE_UNAVAILABLE - управление недоступно, причина в поле manage; CHECK_FAILED - настройки не прошли проверку, в том числе при удалении адреса, который входит в сеть, вписанную в список вручную: пароль с него всё равно принимался бы; RELOAD_FAILED - SSH не принял новые настройки |
| `messages` | object \| null | Служебные сообщения сервера; null, если сбор не удался |
| `messages.at` | string (date-time) | Когда собран список |
| `messages.since` | string (date-time) | С какого времени собраны сообщения: последние 7 дней |
| `messages.truncated` | boolean | true - показаны только последние: сообщений больше 200 или вместе они больше 100 КБ |
| `messages.items` | object[] | Сообщения, новые первыми |
| `messages.items[].id` | string | Постоянный номер записи: по нему принимающий сайт отличает новые сообщения |
| `messages.items[].at` | string (date-time) | Когда отправлено |
| `messages.items[].type` | string | Что произошло, например rebuild - пересборка, migration - миграция базы. Список открытый: незнакомый тип показывать как есть |
| `messages.items[].text` | string \| null | Короткий заголовок, до 300 знаков |
| `messages.items[].done` | string[] | Что получилось, имена |
| `messages.items[].failed` | string[] | Что не получилось, имена |

```json
{
  "v": 1,
  "name": "my-project",
  "at": "2026-12-29T10:00:20Z",
  "uptime_s": 1814400,
  "cpu": {
    "cores": 8,
    "load": [
      0.52,
      0.61,
      0.58
    ]
  },
  "memory": {
    "total_mb": 15990,
    "available_mb": 6120
  },
  "swap": {
    "total_mb": 4095,
    "used_mb": 310
  },
  "disk": {
    "total_gb": 76.4,
    "used_gb": 57.6,
    "free_gb": 18.8
  },
  "containers": {
    "at": "2026-12-29T10:00:00Z",
    "items": [
      {
        "name": "nginx",
        "state": "running",
        "health": "healthy",
        "status": "Up 14 hours (healthy)"
      },
      {
        "name": "web",
        "state": "running",
        "health": null,
        "status": "Up 7 days"
      }
    ]
  },
  "certificates": {
    "at": "2026-12-29T10:00:00Z",
    "items": [
      {
        "name": "example.com",
        "domains": [
          "example.com",
          "www.example.com"
        ],
        "not_after": "2027-03-11T04:22:16Z",
        "days_left": 71
      }
    ]
  },
  "logins": {
    "at": "2026-12-29T10:00:00Z",
    "since": "2026-12-22T10:00:00Z",
    "truncated": false,
    "items": [
      {
        "id": "9f2c4be01d7a5e3386c1f0ab",
        "at": "2026-12-29T09:41:07Z",
        "service": "sudo",
        "user": "root",
        "by": "deploy",
        "ip": null,
        "method": null,
        "key": null
      },
      {
        "id": "03d81c6fa94e27b05512cc9e",
        "at": "2026-12-29T09:40:12Z",
        "service": "sshd",
        "user": "deploy",
        "by": null,
        "ip": "203.0.113.10",
        "method": "publickey",
        "key": "SHA256:отпечаток-ключа"
      }
    ]
  },
  "sessions": {
    "at": "2026-12-29T10:00:00Z",
    "items": [
      {
        "id": "118",
        "user": "deploy",
        "ip": "203.0.113.10",
        "service": "sshd",
        "tty": null,
        "since": "2026-12-29T09:40:12Z",
        "state": "active"
      }
    ]
  },
  "ssh": {
    "at": "2026-12-29T10:00:00Z",
    "root_login": "without-password",
    "password_login": "list",
    "addresses": [
      "203.0.113.10",
      "2001:db8::10"
    ],
    "loaded": true,
    "manage": "on",
    "changes": [
      {
        "id": "5d0c1f7e2b9a4c86a1f3e07d94b2c658",
        "action": "add",
        "address": "2001:db8::10",
        "at": "2026-12-29T09:30:02Z",
        "code": null
      }
    ]
  },
  "messages": {
    "at": "2026-12-29T10:00:00Z",
    "since": "2026-12-22T10:00:00Z",
    "truncated": false,
    "items": [
      {
        "id": "c41a09be7d52f6830e9b17d4",
        "at": "2026-12-29T09:52:30Z",
        "type": "rebuild",
        "text": "Новая страница отчётов",
        "done": [
          "api"
        ],
        "failed": [
          "web"
        ]
      },
      {
        "id": "77e0d2c85b1f4a96a3c8e015",
        "at": "2026-12-29T09:50:11Z",
        "type": "migration",
        "text": null,
        "done": [
          "042_reports"
        ],
        "failed": []
      }
    ]
  }
}
```

**200** - Данные приняты, подойдёт любой код 2xx

**422** - Любой другой код считается неудачей и виден в push.last_error

## Ручки сервиса

Адрес - публичный адрес сервера, его вводят вместе с токеном. Все ручки, кроме подписки, требуют `Authorization: Bearer <key>`.

### POST /monitoring/subscribe

Подписаться

Меняет одноразовый токен на постоянный ключ и включает отправку данных на указанный адрес. Единственная ручка, которая вызывается без ключа. Токен живёт 10 минут и срабатывает один раз. Подписчик может быть только один. Первая отправка придёт через один промежуток после подписки.

**Тело запроса**

| Поле | Тип | Описание |
|---|---|---|
| `token` | string | Одноразовый токен, который выдал владелец |
| `url` | string | Адрес, на который присылать данные. Только https |

```json
{
  "token": "одноразовый-токен",
  "url": "https://example.com/api/monitoring/ingest"
}
```

**200** - Подписка создана

| Поле | Тип | Описание |
|---|---|---|
| `key` | string | Постоянный ключ. Показывается один раз |
| `interval_s` | integer | Промежуток отправки в секундах |

```json
{
  "key": "постоянный-ключ",
  "interval_s": 30
}
```

**400** - Адрес не подходит: нужен https без логина и пароля. Токен остаётся действующим

```json
{
  "detail": {
    "code": "URL_INVALID"
  }
}
```

**401** - Токен неверный, истёк или уже использован

```json
{
  "detail": {
    "code": "TOKEN_INVALID"
  }
}
```

**422** - Тело не JSON, нет token или url либо это не строки

```json
{
  "detail": {
    "code": "REQUEST_INVALID"
  }
}
```

### GET /monitoring/status

Полное состояние

То же, что приходит в отправке, плюс раздел push о самой отправке.

**200** - Состояние сервера

Те же поля, что в отправке, и раздел `push`:

| Поле | Тип | Описание |
|---|---|---|
| `push` | object |  |
| `push.interval_s` | integer | Промежуток отправки в секундах |
| `push.last_ok_at` | string (date-time) \| null | Последняя успешная отправка |
| `push.last_error` | object \| null | Ошибка последней отправки; null, если она прошла успешно |
| `push.last_error.code` | string | HTTP_STATUS, TIMEOUT, TLS_FAILED, CONNECT_FAILED или SEND_FAILED |
| `push.last_error.status` | integer \| null | Код ответа приёмника, только для HTTP_STATUS |
| `push.last_error.error` | string \| null | Исходный текст ошибки, для TLS_FAILED, CONNECT_FAILED и SEND_FAILED |

```json
{
  "push": {
    "interval_s": 30,
    "last_ok_at": "2026-12-29T09:59:50Z",
    "last_error": {
      "code": "HTTP_STATUS",
      "status": 500,
      "error": null
    }
  }
}
```

**401** - Ключ не передан, неверный или подписка отключена

```json
{
  "detail": {
    "code": "KEY_INVALID"
  }
}
```

### GET /monitoring/containers

Контейнеры

Все контейнеры сервера, включая остановленные. Обновляется раз в минуту, время сбора в поле at. Если данных сбора нет, ответ null.

**200** - Список контейнеров

Тело - раздел `containers` из отправки, те же поля; `null`, если данных нет.

**401** - Ключ не передан, неверный или подписка отключена

```json
{
  "detail": {
    "code": "KEY_INVALID"
  }
}
```

### GET /monitoring/certificates

Сертификаты

Сертификаты сервера и сроки их действия. Обновляется раз в минуту, время сбора в поле at. Если данных сбора нет, ответ null.

**200** - Список сертификатов

Тело - раздел `certificates` из отправки, те же поля; `null`, если данных нет.

**401** - Ключ не передан, неверный или подписка отключена

```json
{
  "detail": {
    "code": "KEY_INVALID"
  }
}
```

### GET /monitoring/logins

Входы на сервер

Успешные входы за 7 дней: по SSH, с консоли и переход пользователя в root через su и sudo. Обновляется раз в минуту. Если сбор входов выключен, ответ null.

**200** - Список входов

Тело - раздел `logins` из отправки, те же поля; `null`, если данных нет.

**401** - Ключ не передан, неверный или подписка отключена

```json
{
  "detail": {
    "code": "KEY_INVALID"
  }
}
```

### GET /monitoring/sessions

Кто на сервере сейчас

Открытые сессии. Обновляется раз в минуту. Если сбор входов выключен, ответ null.

**200** - Список сессий

Тело - раздел `sessions` из отправки, те же поля; `null`, если данных нет.

**401** - Ключ не передан, неверный или подписка отключена

```json
{
  "detail": {
    "code": "KEY_INVALID"
  }
}
```

### GET /monitoring/ssh

Вход по SSH

Как настроен вход по SSH, список адресов для входа по паролю и результаты заявок на его изменение. Обновляется раз в минуту. Если показ SSH выключен, ответ null.

**200** - Настройки входа

Тело - раздел `ssh` из отправки, те же поля; `null`, если данных нет.

**401** - Ключ не передан, неверный или подписка отключена

```json
{
  "detail": {
    "code": "KEY_INVALID"
  }
}
```

### GET /monitoring/messages

Служебные сообщения

Что сервер сообщил о себе за 7 дней: пересборки, миграции и другое. Обновляется раз в минуту. Сообщений не было - пустой список, сбор не удался - ответ null.

**200** - Список сообщений

Тело - раздел `messages` из отправки, те же поля; `null`, если данных нет.

**401** - Ключ не передан, неверный или подписка отключена

```json
{
  "detail": {
    "code": "KEY_INVALID"
  }
}
```

### POST /monitoring/ssh/changes

Изменить список адресов SSH

Добавляет или удаляет один адрес, с которого разрешён вход по паролю. Ответ 202 значит, что заявка принята; сервер применяет её в течение минуты. Результат - в changes у GET /monitoring/ssh и в отправке, запись с тем же id. Добавить имеющийся адрес или удалить отсутствующий - не ошибка.

**Тело запроса**

| Поле | Тип | Описание |
|---|---|---|
| `action` | "add" \| "remove" | add - разрешить вход по паролю с адреса, remove - убрать |
| `address` | string | Один адрес IPv4 или IPv6 без маски, кроме 127.0.0.1 и ::1 |

```json
{
  "action": "add",
  "address": "203.0.113.10"
}
```

**202** - Заявка принята

| Поле | Тип | Описание |
|---|---|---|
| `id` | string | Номер заявки: по нему искать результат в changes |

```json
{
  "id": "5d0c1f7e2b9a4c86a1f3e07d94b2c658"
}
```

**400** - Нужен один адрес IPv4 или IPv6: без маски и не адрес самой машины вроде 127.0.0.1

```json
{
  "detail": {
    "code": "ADDRESS_INVALID"
  }
}
```

**401** - Ключ не передан, неверный или подписка отключена

```json
{
  "detail": {
    "code": "KEY_INVALID"
  }
}
```

**409** - MANAGE_UNAVAILABLE - список менять нельзя, причина в manage (значения - в описании раздела ssh). CHANGE_PENDING - предыдущая заявка ещё не обработана, повторить через минуту

```json
{
  "detail": {
    "code": "MANAGE_UNAVAILABLE",
    "manage": "off"
  }
}
```

**422** - Тело не JSON, action не add и не remove либо нет address

```json
{
  "detail": {
    "code": "REQUEST_INVALID"
  }
}
```

**503** - Нет свежих данных о SSH с сервера: сбор выключен, не удался или не запускался больше 3 минут

```json
{
  "detail": {
    "code": "HOST_STALE"
  }
}
```

### PATCH /monitoring/settings

Изменить промежуток отправки

Новый промежуток действует сразу.

**Тело запроса**

| Поле | Тип | Описание |
|---|---|---|
| `interval_s` | integer | Промежуток отправки в секундах, от 10 до 3600 |

```json
{
  "interval_s": 60
}
```

**200** - Промежуток изменён

| Поле | Тип | Описание |
|---|---|---|
| `interval_s` | integer | Промежуток отправки в секундах, от 10 до 3600 |

```json
{
  "interval_s": 60
}
```

**401** - Ключ не передан, неверный или подписка отключена

```json
{
  "detail": {
    "code": "KEY_INVALID"
  }
}
```

**422** - Тело не JSON или interval_s не целое число от 10 до 3600

```json
{
  "detail": {
    "code": "REQUEST_INVALID"
  }
}
```

### GET /monitoring/schema

Описание ручек

Этот документ в формате OpenAPI.

**200** - Документ OpenAPI

**401** - Ключ не передан, неверный или подписка отключена

```json
{
  "detail": {
    "code": "KEY_INVALID"
  }
}
```
