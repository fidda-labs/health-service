# health-service

Показывает состояние сервера вашему основному сайту: метрики хоста, контейнеры, сертификаты, входы на сервер, настройки SSH и служебные сообщения. Раз в N секунд сам отправляет данные подписчику и отвечает на запросы. Оценок «ок / не ок» не даёт: что считать проблемой, решает основной сайт.

Ставится по одному на каждый сервер. Без БД и Redis, состояние в одном файле.

Здесь - установка и работа сервиса. Что приходит на сайт и какие есть ручки - в [CONTRACT.md](CONTRACT.md).

| Часть | Что делает |
|---|---|
| `main.py` | Ручки, документация, команды `token`, `status`, `disconnect` |
| `push.py` | Цикл отправки |
| `report.py` | Метрики хоста, чтение файлов сбора, модели |
| `ssh_changes.py` | Заявка на изменение списка адресов SSH |
| `state.py` | Состояние подписки: JSON в томе `/state` |
| `collect.py` | На хосте через cron: пишет в файл контейнеры, сертификаты, входы, сессии и сообщения |
| `ssh_access.py` | На хосте через cron, необязательно: показывает настройки SSH, меняет список адресов |
| `host_common.py` | Общее для двух предыдущих и контейнера |
| `message.py` | На хосте команда `health-message`: сообщение основному сайту |

`docker.sock` и ключи сертификатов в контейнер не монтируются: он видит только папку с готовыми файлами, на чтение, и папку для заявок.

## Установка

Нужны Linux, Docker с compose, git, python3, openssl, cron и домен, который указывает на сервер. Все команды - от root. Домен `monitoring.example.com` в примерах заменить своим.

### 1. Код и сборщик

```bash
git clone https://github.com/fidda-labs/health-service.git /opt/health-service
install -d -m 755 /usr/local/lib/health_service /var/lib/health_service
install -d -m 770 -g 8620 /var/lib/health_service_requests
install -m 644 /opt/health-service/{collect,ssh_access,host_common}.py /usr/local/lib/health_service/
install -m 755 /opt/health-service/message.py /usr/local/bin/health-message
```

Cron запускает `collect.py` и `ssh_access.py` от root, поэтому они лежат копией там, куда пишет только root: иначе любой, кто может менять папку с кодом, получил бы права root.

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
      # Нужна только для управления списком адресов SSH.
      - /var/lib/health_service_requests:/requests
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
| `--logins` собирать входы и открытые сессии, см. «Входы и сессии» | выключено |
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

## Входы и сессии

Включить: дописать `--logins` в строку cron с `collect.py`. Выключить: убрать. Без него разделы `logins` и `sessions` - `null`.

- `logins` - успешные входы за 7 дней: по SSH, с консоли, переход пользователя в root через `su` и `sudo`. Не больше 200 последних; при обрезке `truncated: true`, входы по SSH и с консоли остаются в первую очередь. Неудачные попытки и команды `sudo` не собираются.
- `sessions` - кто на сервере сейчас.

Нужен systemd. Чтобы входы не терялись при перезагрузке, журнал должен храниться на диске: есть папка `/var/log/journal`; если нет - `mkdir -p /var/log/journal && systemctl restart systemd-journald`. `LogLevel` в настройках SSH - не ниже `INFO`, это значение по умолчанию.

## SSH

Показывает, разрешён ли вход root, откуда принимается пароль и список адресов для входа по паролю. С управлением список меняется через `POST /monitoring/ssh/changes`.

Список касается **только пароля**: вход по ключу работает с любого адреса.

**Показ.** Ещё одна строка в crontab root:

```cron
* * * * * /usr/bin/python3 /usr/local/lib/health_service/ssh_access.py 2>&1 | logger -t health_ssh
```

Настройки читаются из файлов. `loaded: false` - файлы или их папку меняли после последней перезагрузки SSH, действовать может прежнее. Если правки верны: `sshd -t && systemctl reload ssh`.

**Управление.** В этой же строке `ssh_access.py --manage`.

> Тот, у кого ключ подписки, или тот, кто захватил контейнер, сможет добавить в список свой адрес и убрать ваши. До включения `--manage` нужен рабочий вход на сервер по ключу SSH или консоль хостинга.

Папка заявок из шагов 1 и 2 должна быть создана и подключена. Выключить управление - убрать `--manage`; выключить всё - убрать строку и удалить `/var/lib/health_service/ssh.json`. Сам список при этом продолжает действовать.

**Создать список**, если его на сервере нет (`manage: not_configured`). Через API это не делается, только вручную от root:

> Команда закрывает вход по паролю со всех остальных адресов. Держать открытой вторую сессию SSH и не закрывать её, пока вход в новом окне не проверен.

```bash
python3 /usr/local/lib/health_service/ssh_access.py init --address 203.0.113.10 --address 2001:db8::10
```

Указать свой адрес, с которого подключаетесь, лучше два. Создаётся `/etc/ssh/sshd_config.d/00-password-whitelist.conf`:

```
PasswordAuthentication no
KbdInteractiveAuthentication no
Match Address 203.0.113.10,2001:db8::10
    PasswordAuthentication yes
```

Этот файл и есть список, второго нет. Отменить: удалить его, затем `sshd -t && systemctl reload ssh` (в части систем служба называется `sshd`).

Править можно и вручную, сохраняя этот вид, затем `sshd -t && systemctl reload ssh`. Вписанная вручную сеть (`198.51.100.0/24`) остаётся в списке. Через API - только отдельные адреса, всего до 20; последний внешний адрес удалить нельзя. Перед применением настройки проверяются, при любой ошибке возвращается прежний файл. Адрес внутри вписанной вручную сети отдельно не удалить: заявка вернёт `CHECK_FAILED`.

| `manage` | Что делать |
|---|---|
| `on` | Управление работает |
| `off` | В cron нет `--manage` |
| `not_configured` | Списка нет, создать через `init` |
| `unrecognized` | Файл не в том виде, что выше: привести к нему |
| `not_loaded` | `loaded: false`, см. выше: проверить файл и выполнить `sshd -t && systemctl reload ssh` |

Ошибки и выполненные заявки: `journalctl -t health_ssh`.

## Служебные сообщения

Сервер сам сообщает, что на нём произошло. Любой скрипт, запущенный от root, шлёт своё одной командой:

```bash
health-message ТИП [--text="короткий заголовок"] [--done имя ...] [--failed имя ...]
```

Тип - латинские строчные буквы, цифры и `_`, до 32 знаков. Список открытый: `rebuild`, `migration`, `backup` или любой свой. Пример для своего скрипта:

```bash
if /opt/backup/run.sh; then
  timeout 5 /usr/local/bin/health-message backup --done database >/dev/null 2>&1 || true
else
  timeout 5 /usr/local/bin/health-message backup --failed database >/dev/null 2>&1 || true
fi
```

`timeout` и `|| true` - чтобы скрипт работал как раньше, даже если команды нет. Полный путь нужен в cron.

- Только имена и короткий заголовок. Вывод команд не передавать: там бывают пароли и ключи, а сообщение уходит на другой сайт.
- Частые скрипты пусть шлют только ошибки: хранятся 7 дней, но отдаётся не больше 200 последних.
- Длинное обрезается, а не отклоняется: текст до 300 знаков, имя до 100. Имён больше 100 - остаются 99 и строка «и ещё N». Переносы строк становятся пробелами. Все сообщения вместе - до 100 КБ. Старые сверх 200 или 100 КБ не отдаются, тогда у раздела `truncated: true`.

Включать ничего не нужно, сообщения собирает `collect.py`. На сайте появляются в течение минуты и одного промежутка отправки. Проверить: `journalctl -t health_message`. Нужен systemd, про хранение журнала - в «Входы и сессии».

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

Для принимающего сайта:

- `logins` и `messages` копить у себя по `id`: в отправке только последние 7 дней. Незнакомый `type` сообщения показывать как есть. `sessions` и `ssh` заменять целиком.
- Любой раздел может быть `null`. Незнакомые поля не должны ломать приём: новые добавляются без смены `v`.
- Принимать тело до 256 КБ: входы занимают до 50 КБ, сообщения до 100 КБ, остальное зависит от числа контейнеров. Обычно отправка в несколько раз меньше.

## Ручки

Все, кроме подписки, требуют `Authorization: Bearer <key>`. Поля, ошибки и примеры, включая формат отправки, - в [CONTRACT.md](CONTRACT.md); то же в формате OpenAPI отдаёт `GET /monitoring/schema`.

| Ручка | Что делает |
|---|---|
| `POST /monitoring/subscribe` | Меняет токен на ключ |
| `GET /monitoring/status` | Полное состояние и сведения об отправке |
| `GET /monitoring/containers` | Контейнеры |
| `GET /monitoring/certificates` | Сертификаты |
| `GET /monitoring/logins` | Входы за 7 дней |
| `GET /monitoring/sessions` | Кто на сервере сейчас |
| `GET /monitoring/ssh` | Настройки SSH, список адресов, результаты заявок |
| `GET /monitoring/messages` | Служебные сообщения за 7 дней |
| `POST /monitoring/ssh/changes` | Заявка на изменение списка, `{"action": "add", "address": "203.0.113.10"}`, `add` или `remove`. Применяется в течение минуты |
| `PATCH /monitoring/settings` | Промежуток отправки, `{"interval_s": 60}`, от 10 до 3600 |
| `GET /monitoring/schema` | Описание ручек |

### Своя админка

Необязательно: то же, что команды, но по HTTP внутри сети Docker. Задать `HEALTH_INTERNAL_SECRET` (`openssl rand -hex 32`) и передавать его в заголовке `X-Internal-Secret`: `POST /internal/token`, `GET` и `DELETE /internal/subscription`, `GET /internal/schema`.

## Обновление с GitHub

```bash
git -C /opt/health-service pull
docker compose up -d --build health_service   # в папке с docker-compose.yml
install -m 644 /opt/health-service/{collect,ssh_access,host_common}.py /usr/local/lib/health_service/
install -m 755 /opt/health-service/message.py /usr/local/bin/health-message
```

Порядок важен: сначала контейнер, потом файлы для cron. Если обновляется версия, где ещё не было `ssh_access.py`, то до сборки создать папку заявок (шаг 1) и добавить её в compose (шаг 2). Новые файлы сбора читает только группа 8620, она есть лишь в новом контейнере; со старым контейнеры и сертификаты станут `null`.

Подписка и ключ сохраняются: они в томе `health_state`. Его удаляет `docker compose down -v`, после этого нужна новая подписка. Версия формата данных - в поле `v`.
