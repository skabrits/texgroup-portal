# Python-источники

Интегратор может загрузить файл `.py` в карточку источника. Работу с транспортом, выдачу секретов и запуск контейнера настраивает оператор сервера. Для каждого источника выделяется свой слот. Веб-процесс публикует задание в файловую очередь, а доверенный диспетчер на хосте создаёт для него одноразовый контейнер.

## Установка через Compose на servachok

Установщик запускает сервис `runner` и готовит источник **TeXgroup · импорт Python** со слотом `texgroup`. Диспетчер имеет доступ к Docker Engine и фактически управляет хостом. Веб-приложению, IAM и контейнеру адаптера сокет Docker недоступен. Задание запускается с отключённой сетью и получает данные через разрешённые запросы к посреднику. Стартовая политика разрешает пустой список маршрутов. Мастер проверяет два задания на встроенном примере без записи демонстрационных данных в каталог.

1. На сервере в `/home/texgroup/texgroup-portal` откройте `sudoedit config/runner/texgroup.json`. Добавьте только нужные маршруты в `routes` по примерам ниже. Для файлов внутри `config/runner/` используйте контейнерный путь `/etc/texgroup/adapters/`. Политика и ключи должны читаться процессом 10002 с группой 10001. Для файлов используйте владельца `root:10001` и режим `0640`.
2. Выполните `sudo docker compose run --rm --no-deps runner --slot texgroup --spool /spool --policy /etc/texgroup/adapters/texgroup.json --check`. После успешной проверки выполните `sudo docker compose restart runner`.
3. С ролью «Интеграции» откройте **Источники данных → TeXgroup · импорт Python**. Загрузите код, активируйте версию, выполните пробный импорт и проверьте записи перед синхронизацией. Для расписания настройте интервал. Установка через systemd ниже предназначена для самостоятельного размещения диспетчера.

## Контракт версии 1

Загрузите отдельный файл в UTF-8 размером до 256 КиБ с функцией `pull`. Обязателен словарь результата со всеми тремя ключами. Ограничения одного пакета составляют 5 000 записей, 4 МиБ данных и 8 192 символа курсора. Дополнительные модули стандартной библиотеки доступны сразу.

```python
API_VERSION = 1

def pull(config: dict, cursor: str | None, fetch) -> dict:
    import json
    rows = json.loads(fetch("GET", config["url"], headers={"Accept": "application/json"}))
    return {
        "records": [
            {"entity": "equipment", "external_id": str(row["id"]),
             "version": str(row["revision"]), "data": {"title": row["name"]}}
            for row in rows
        ],
        "cursor": None,
        "complete": True,
    }
```

| Поле | Смысл |
|---|---|
| `config` | Объект JSON до 192 КиБ. Содержит публичные настройки источника, например `{"url":"source://stock/export"}`. Секреты задаются на хосте. |
| `cursor` | Значение из последнего успешно принятого пакета или `None` при первом чтении. |
| `fetch(method, url, *, headers=None, body=None) -> bytes` | Запрашивает один опубликованный маршрут. Тело принимает `bytes` или UTF-8 строку. Ошибка доступа или источника вызывает `OSError`. |
| `entity`, `external_id`, `version` | Непустые строки. Пара типа и внешнего ID уникальна внутри пакета. При обновлении ID сохраняется. |
| `data` | Объект полей доменного типа, набор проверяет портал. Внешний идентификатор источника задаёт сам портал. |
| `deleted`, `url` | Необязательные признак удаления и ссылка на оригинал. У удаления допустим пустой `data`. |
| `complete` | `true` означает **полный снимок объявленной области**. Отсутствующая запись по правилам импортёра может стать недоступной. У дельты, включая пустую, указывайте `false`. |

Для изменения и удаления записи отправляйте ту же пару `entity` и `external_id`. Экземпляр повторяющегося календарного события имеет стабильный идентификатор, привязанный к исходному времени экземпляра. Рабочий пример `adapters/demo.py` поддерживает полный снимок, инкремент и удаление. Файл `examples/demo-feed.json` пригоден для автономной проверки.

## Источник и образ

Пример для отдельной тестовой установки. Дополните соответствующие разделы в `config/portal.yaml`, задайте `RUNNER_ENABLED=1` в `.env`. Укажите фактического владельца в настройках источника, если его требует выбранная область доступа.

```yaml
runner_slots: [demo]
sources:
  demo:
    title: Инвентарь площадки
    adapter: python
    slot: demo
    entities: [equipment, calendar]
    directions: [sound]
    visibility: team
    impact: info
    interval_minutes: 0
```

На Linux-сервере установите проект в `/opt/texgroup`. Команды предполагают установленный Docker Engine с Compose, systemd и Python 3.12. Хостовый диспетчер использует стандартную библиотеку. Для дополнительного маршрута к PostgreSQL его окружению нужен `psycopg` 3 с драйвером libpq. Для собственной виртуальной среды укажите её Python в `ExecStart` службы.

```sh
cd /opt/texgroup
docker compose -f ops/adapters.compose.yaml pull

getent group 10001 >/dev/null || sudo groupadd --gid 10001 texgroup-portal
portal_group=$(getent group 10001 | cut -d: -f1)
getent group texgroup-runner >/dev/null || sudo groupadd --system texgroup-runner
id texgroup-runner >/dev/null 2>&1 || sudo useradd --system --gid texgroup-runner --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin texgroup-runner
sudo usermod -aG "docker,${portal_group}" texgroup-runner
sudo install -d -o root -g "$portal_group" -m 0751 /var/lib/texgroup-runtime /var/lib/texgroup-runtime/runner
sudo install -d -o texgroup-runner -g "$portal_group" -m 2750 /var/lib/texgroup-runtime/runner/demo
sudo install -d -o texgroup-runner -g "$portal_group" -m 2770 /var/lib/texgroup-runtime/runner/demo/in
sudo install -d -o texgroup-runner -g "$portal_group" -m 2750 /var/lib/texgroup-runtime/runner/demo/out
sudo install -d -o root -g texgroup-runner -m 0750 /etc/texgroup/adapters
sudo install -o root -g texgroup-runner -m 0640 runner/demo.policy.json /etc/texgroup/adapters/demo.json
sudo install -m 0644 runner/texgroup-adapter@.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now texgroup-adapter@demo

docker compose -f compose.yaml -f ops/runner-spool.compose.yaml up -d
docker compose -f compose.yaml -f ops/runner-spool.compose.yaml exec -T worker python -m runner.smoke --slot demo
```

Зафиксируйте overlay в своей команде эксплуатации. Для штатного инструмента укажите `python ops/portalctl.py --overlay ops/runner-spool.compose.yaml` перед подкомандой. Хостовый каталог очереди должен совпадать с `RUNNER_HOST_DIR` и путём в unit. Группа `docker` даёт управление Docker-хостом. Предоставьте её выделенному операторскому процессу. Веб-приложение и контейнер адаптера работают с другими UID. Приведённые команды рассчитаны на обычную Linux-установку Engine с отображением UID контейнера 10001 на UID хоста 10001. У rootless Docker или userns-remap используйте фактические отображённые ID, отдельный сокет Engine и соответствующий пользовательский unit.

Загрузите `adapters/demo.py` в «Источники данных», активируйте версию, откройте предварительный просмотр и запустите синхронизацию. Для прогона с пустой конфигурацией демонстрационный модуль строит собственный набор данных. Можно указать `url` опубликованного маршрута к JSON. После проверки задайте расписание обновлений в карточке источника.

## Маршруты источника

Политику читает хост при запуске процесса слота. Для изменения примените `sudo systemctl restart texgroup-adapter@demo`. Пример на три типа источников приведён ниже. Каждая учётная запись должна иметь доступ только для чтения выбранного источника.

```json
{
  "slot": "demo",
  "routes": [
    {
      "url": "https://calendar.example.org/remote.php/dav/calendars/tech/events/",
      "methods": ["REPORT"],
      "authorization_file": "/etc/texgroup/credentials/demo-calendar"
    },
    {
      "url": "source://stock/feed",
      "file": "/srv/texgroup-exports/stock.json"
    },
    {
      "url": "source://stock/rows",
      "driver": "sqlite",
      "sqlite_file": "/srv/texgroup-exports/catalog.sqlite",
      "query_file": "/etc/texgroup/adapters/export.sql",
      "query": ["cursor"]
    }
  ]
}
```

* HTTPS-маршрут задаёт точные схему, узел, порт, путь и список методов. Для API со страницами укажите, например, `"query":["cursor","page"]`. Разрешаются `GET`, `HEAD`, `REPORT`, `PROPFIND`, каждый метод включается в конкретном маршруте. Посредник принимает заголовки `Accept`, `Content-Type`, `Depth` со значением `0` или `1` для последнего. Переадресация считается ошибкой источника. Сетевой адрес фиксируется до установления TLS-соединения, сертификат проверяется по имени узла. Для внутреннего HTTPS-сервиса укажите его конкретные числовые IP в `connect_ips`, для корпоративного CA — путь к PEM в `ca_file`. При DNS-разрешении по умолчанию выбираются глобальные IP. Поле `authorization_file` указывает на файл с одним значением Authorization, например токеном Bearer или Basic с паролем приложения. Содержимое получает только посредник.
* `source://...` отображается на единственный указанный файл или на заранее заданный SQL-запрос. Путь и запрос контролирует оператор. Для SQLite запрос использует параметр `:cursor`, например `SELECT id, name, revision FROM items WHERE id > CAST(COALESCE(:cursor, '0') AS integer) ORDER BY id LIMIT 500`. Явно договоритесь с источником о надёжном формате курсора. Для нескольких обновлений одной строки нужен журнал изменений или версия с однозначным порядком.
* Для внешней PostgreSQL укажите `"driver":"postgresql"`, `"dsn_file":"/etc/texgroup/credentials/external-dsn"`, `query_file` и `query`. Параметр в SQL записывается как `%(cursor)s`. В DSN укажите хост, имя внешней базы, пользователя с SELECT на нужное представление и параметры проверки TLS. У SQLite включён режим чтения, у PostgreSQL запрос исполняется в транзакции READ ONLY с таймаутом. Максимум одной выборки составляет 1 000 строк и 4 МиБ. Драйвер PostgreSQL требуется только диспетчеру соответствующего источника.
* Пустые `routes` подходят для автономного источника. Код на Python получает нормализованные байты через Unix-сокет, секреты остаются у посредника. Источнику со специфическим протоколом можно предоставить отдельный шлюз HTTPS или опубликованное представление базы.

Проверьте схему перед перезапуском. Команда выполняет локальную валидацию политики. Доступность и права целевого сервиса проверяйте пробным чтением конкретного источника.

```sh
python3 -m runner.supervisor --slot demo --spool /var/lib/texgroup-runtime/runner --policy runner/demo.policy.json --check
```

## Установка зафиксированной версии из Git

Скопируйте проверенный commit ID и SHA-256 отдельного файла из манифеста релиза. Учётная запись именованного ключа должна иметь права интегратора, а его область — разрешать обновление кода конкретного источника. Файл ключа читает локальная команда. В Git и YAML ключ не добавляется.

```sh
ops/install-adapter --repo /srv/repositories/texgroup-sources \
  --commit "$SOURCE_COMMIT" --path adapters/venue.py --sha256 "$SOURCE_SHA256" \
  --portal https://texgroup.example.org --source "$SOURCE_ID" \
  --token-file /etc/texgroup/credentials/portal-source-key
```

Команда читает Git blob по полному ID коммита, проверяет тип файла, размер и SHA-256, затем использует тот же маршрут загрузки, что и интерфейс. Версию активируйте после предварительного контроля её происхождения. Дополнительные зависимости Python устанавливает оператор на этапе сборки производного образа с закреплёнными версиями. Задайте имя образа через `--image` для соответствующего экземпляра службы.

## Обмен и проверка

На входе `RUNNER_DIR/<slot>/in/<uuid>.json` содержит поля `id`, `digest`, `payload`. В `payload` находятся `protocol=1`, слот, файл Base64, JSON-конфигурация и курсор. `digest` — SHA-256 канонического JSON (`sort_keys=True`, UTF-8, разделители `,` и `:`). На выходе `out/<uuid>.json` содержит номер протокола, UUID, слот, digest, статус и пакет либо фиксированный код ошибки. Веб-процесс читает вход и сверяет эти поля перед обработкой пакета. Публикация использует временный файл и атомарную жёсткую ссылку внутри одного каталога. Один UUID с другими параметрами отклоняется. Владелец `out` — служба на хосте. Для связывания задания с повторяемой операцией вызывающий код может передать сохранённый UUID в `runner.client.submit` и получать результат через `poll`. Курсор источника обновляется на прикладном уровне после фиксации импорта.

Диспетчер обрабатывает один запрос на слот одновременно. Задание старше 10 минут отклоняется, завершённые файлы обмена служба удаляет через сутки. Песочница запускается без сети, с доступным только для чтения корнем, снятыми capabilities, 128 МиБ памяти, 0,5 CPU, 16 PID и 8 МиБ временного пространства. Лимит на задание — 45 секунд. Каждый запуск получает только свой stdin и сокет посредника. Посредник обслуживает не более 48 запросов и 12 МиБ ответов за запуск. Для записи во внешний источник нужен отдельный прикладной контракт и явно выданное разрешение. Данный контракт реализует чтение.

```sh
python -m unittest -v tests.test_runner tests.test_calendar
systemd-analyze verify runner/texgroup-adapter@.service
```

Модульные проверки исполняют встроенный пример, проверяют повтор по UUID, просроченные задания, привязку результата к слоту и версии входа, файловый маршрут, выборку SQLite, формат обмена через пару сокетов, отклонение незаявленных маршрутов, TLS с локальным тестовым сертификатом и установку проверенного Git blob через тестовое HTTP API. Команда `runner.smoke` выше проверяет реальный хостовый dispatcher и два последовательных контейнера на вашем Docker Engine. Для проверки внешней PostgreSQL и конкретной установки CalDAV с её сертификатом и учётными данными нужен соответствующий тестовый источник.

Описание драйвера изоляции и ограничений контейнеров приведено в документации Docker. [Сеть none](https://docs.docker.com/engine/network/drivers/none/), [ограничения ресурсов](https://docs.docker.com/engine/containers/resource_constraints/), [параметры запуска](https://docs.docker.com/engine/containers/run/).
