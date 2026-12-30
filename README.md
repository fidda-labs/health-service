# health-service

Показывает состояние сервера вашему основному сайту: метрики хоста, контейнеры, сертификаты. Раз в N секунд сам отправляет данные подписчику и отвечает на запросы. Оценок «ок / не ок» не даёт: что считать проблемой, решает основной сайт.

Ставится по одному на каждый сервер. Без БД и Redis, состояние в одном файле.

| Часть | Что делает |
|---|---|
| `main.py` | Ручки, документация, команды `token`, `status`, `disconnect` |
| `push.py` | Цикл отправки |
| `report.py` | Метрики хоста, чтение файла сбора, модели |
| `state.py` | Состояние подписки: JSON в томе `/state` |
| `collect.py` | Запускается на хосте через cron, пишет контейнеры и сертификаты в файл |

`docker.sock` и ключи сертификатов в контейнер не монтируются: он видит только папку с готовым файлом, на чтение.

## Установка

Нужны Linux, Docker с compose, git, python3, openssl, cron и домен, который указывает на сервер. Все команды - от root. Домен `monitoring.example.com` в примерах заменить своим.

### 1. Код и сборщик

```bash
git clone https://github.com/fidda-labs/health-service.git /opt/health-service
install -d -m 755 /usr/local/lib/health_service /var/lib/health_service
install -m 644 /opt/health-service/collect.py /usr/local/lib/health_service/collect.py
```

Cron запускает `collect.py` от root, поэтому он лежит копией там, куда пишет только root: иначе любой, кто может менять папку с кодом, получил бы права root.

### 2. Compose

Блок добавить в `docker-compose.yml` своего проекта. Проекта нет - создать `/opt/health/docker-compose.yml` с этим содержимым.

```yaml
services:
  health_service:
    build: /opt/health-service
    environment:
      PROJECT_NAME: my-project
      PUBLIC_URL: https://monitoring.example.com
    volumes:
      - health_state:/state
      - /var/lib/health_service:/collect:ro
    # Только если nginx стоит на хосте. Для nginx в Docker эти две строки убрать.
    ports:
      - "127.0.0.1:8620:8620"
    logging:
      driver: json-file
      options:
        max-size: "10m"
        max-file: "3"
    restart: unless-stopped

volumes:
  health_state:
```

| Переменная | Смысл |
|---|---|
| `PROJECT_NAME` | Имя сервера или проекта, поле `name` в данных |
| `PUBLIC_URL` | Публичный адрес сервиса без `/monitoring`, его вводят на основном сайте вместе с токеном |
| `HEALTH_INTERNAL_SECRET` | Необязательно, см. «Своя админка». Не задана - `/internal/*` закрыты |

Запуск, в папке с `docker-compose.yml`:

```bash
docker compose up -d --build health_service
```

Процесс строго один: второй удвоит отправку. Не добавлять `--workers` и `replicas`.

### 3. Nginx

Наружу отдавать только `/monitoring/`; `/internal/` и порт 8620 не открывать. Нужен один из двух вариантов.

**Nginx на хосте.** Файл `/etc/nginx/conf.d/health-service.conf`:

```nginx
limit_req_zone $binary_remote_addr zone=health_monitoring:1m rate=5r/s;

server {
    listen 80;
    server_name monitoring.example.com;

    location ^~ /monitoring/ {
        limit_req zone=health_monitoring burst=20 nodelay;
        client_max_body_size 16k;
        proxy_pass http://127.0.0.1:8620;
        proxy_set_header Host $host;
    }

    location / {
        return 404;
    }
}
```

```bash
nginx -t && systemctl reload nginx
certbot --nginx -d monitoring.example.com   # пакеты certbot и python3-certbot-nginx; добавит HTTPS в этот файл
```

Если у домена уже есть `server` с HTTPS, добавить в него только `location ^~ /monitoring/`, а строку `limit_req_zone` - в блок `http`.

**Nginx в Docker.** `limit_req_zone` из примера выше - в блок `http`, а в `server` с HTTPS:

```nginx
location ^~ /monitoring/ {
    limit_req zone=health_monitoring burst=20 nodelay;
    client_max_body_size 16k;
    resolver 127.0.0.11 valid=10s ipv6=off;
    set $health_upstream "health_service";
    proxy_pass http://$health_upstream:8620;
    proxy_set_header Host $host;
}
```

Контейнеры nginx и `health_service` должны быть в одной сети compose. В одном `docker-compose.yml` без раздела `networks` это уже так; иначе указать сервису сеть nginx. Затем в контейнере nginx: `nginx -t`, `nginx -s reload`.

### 4. Cron

Именно в crontab root (`crontab -e` от root): нужны доступ к Docker и чтение папок с сертификатами. Одна строка, по тому, где стоит certbot.

Certbot в Docker, сертификаты в именованном томе с `certbot` в имени:

```cron
* * * * * /usr/bin/python3 /usr/local/lib/health_service/collect.py 2>&1 | logger -t health_collect
```

Certbot в Docker, сертификаты в обычной папке: та же строка с `--certs '/путь/к/папке/live/*/fullchain.pem'`.

Certbot на хосте:

```cron
* * * * * /usr/bin/python3 /usr/local/lib/health_service/collect.py --certs '/etc/letsencrypt/live/*/fullchain.pem' 2>&1 | logger -t health_collect
```

| Параметр | По умолчанию |
|---|---|
| `--certs` маска сертификатов, в кавычках. Имя сертификата - папка файла | `/var/lib/docker/volumes/*certbot*/_data/live/*/fullchain.pem` |
| `--cert ИМЯ=ПУТЬ` отдельный сертификат вне маски, необязательно, можно несколько | нет |
| `--out` папка файла сбора | `/var/lib/health_service` |

Маска ничего не нашла - строка об этом в журнале. Её нет, если задан только `--cert` без `--certs`. Сертификатов на сервере нет совсем - `--certs ''`.

### 5. Проверка

```bash
docker compose ps health_service                        # Up
ls -l /var/lib/health_service/collected.json            # через минуту: свежее время
journalctl -t health_collect -n 20                      # ошибок сбора нет
curl -i https://monitoring.example.com/monitoring/status      # 401 и KEY_INVALID: сервис доступен
curl -i https://monitoring.example.com/internal/subscription  # не должно быть {"detail":"Forbidden"}: иначе /internal/ открыт наружу
```

Cron не запускается - данные остаются прежними, это видно по старому `at`. Не ответил Docker - `containers: null`.

## Подписка

1. Получить токен, в папке с `docker-compose.yml`:

   ```bash
   docker compose exec health_service python main.py token
   ```

   Живёт 10 минут, срабатывает один раз, новый токен гасит прежний.
2. Ввести адрес и токен на основном сайте. Сайт делает запрос:

   ```bash
   curl -X POST https://monitoring.example.com/monitoring/subscribe \
     -H 'Content-Type: application/json' \
     -d '{"token":"ТОКЕН","url":"https://example.com/api/monitoring/ingest"}'
   ```

   `url` - адрес основного сайта, который принимает данные. В ответ приходит постоянный `key`. Сохранить его: повторно он не выдаётся.
3. Через один промежуток (30 секунд) приходит первая отправка. Проверить: `docker compose exec health_service python main.py status`, в `last_ok_at` появится время, `last_error` - `null`.

Подписчик один. Сменить его или выдать новый ключ: `docker compose exec health_service python main.py disconnect` и подписаться заново. Старый ключ сразу перестаёт работать.

## Отправка

`POST` на адрес подписчика с `Authorization: Bearer <key>`. Успех - любой 2xx за 5 секунд. Не повторяется и не накапливается, попытки идут до отключения подписчика. Только https с действующим сертификатом, по перенаправлениям не ходит.

Ошибка последней отправки, `last_error`: `{"code","status","error"}`, `null` после успешной.

| `code` | Когда | Данные |
|---|---|---|
| `HTTP_STATUS` | приёмник ответил не 2xx | `status` |
| `TIMEOUT` | нет ответа за 5 секунд | |
| `TLS_FAILED` | сертификат приёмника не прошёл проверку | `error` |
| `CONNECT_FAILED` | нет соединения, не найден адрес | `error` |
| `SEND_FAILED` | прочее | `error` |

## Ручки

Все, кроме подписки, требуют `Authorization: Bearer <key>`. Поля, ошибки и примеры, включая формат отправки (раздел `webhooks`), - в `GET /monitoring/schema` (OpenAPI).

| Ручка | Что делает |
|---|---|
| `POST /monitoring/subscribe` | Меняет токен на ключ |
| `GET /monitoring/status` | Полное состояние и сведения об отправке |
| `GET /monitoring/containers` | Контейнеры |
| `GET /monitoring/certificates` | Сертификаты |
| `PATCH /monitoring/settings` | Промежуток отправки, `{"interval_s": 60}`, от 10 до 3600 |
| `GET /monitoring/schema` | Описание ручек |

### Своя админка

Необязательно: то же, что команды, но по HTTP внутри сети Docker. Задать `HEALTH_INTERNAL_SECRET` (`openssl rand -hex 32`) и передавать его в заголовке `X-Internal-Secret`: `POST /internal/token`, `GET` и `DELETE /internal/subscription`, `GET /internal/schema`.

## Обновление с GitHub

```bash
git -C /opt/health-service pull
install -m 644 /opt/health-service/collect.py /usr/local/lib/health_service/collect.py
docker compose up -d --build health_service   # в папке с docker-compose.yml
```

Подписка и ключ сохраняются: они в томе `health_state`. Его удаляет `docker compose down -v`, после этого нужна новая подписка. Версия формата данных - в поле `v`.
