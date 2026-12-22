# Примеры для локального API

[Автоматическая подготовка ежегодных мероприятий, запрос состояния проекта и чтение изменений](links-and-automation.md)

`examples/cli_demo.py` работает с `http://127.0.0.1`, проверяет признак `demo`, использует отдельные сессионные cookie для каждого пользователя и передаёт `Origin` при изменениях. Он выполняется на Python 3.11+ из стандартной библиотеки. Адрес всегда задан числовым loopback. Прокси из окружения и переходы по HTTP-редиректам отключены.

## От черновика до календаря

В корне проекта запустите демонстрационную установку и сценарий.

```bash
python3 ops/init.py --demo
docker compose --env-file .env.demo up -d --no-build --wait
python3 examples/cli_demo.py scenario
```

Если локальный сервер запущен на другом порту, укажите его перед подкомандой, например `python3 examples/cli_demo.py --port 8000 scenario`. Значение `PUBLIC_URL` сервера должно совпадать с адресом `Origin`, включая порт.

| Действие | Запрос | Проверка |
|---|---|---|
| Войти четырьмя пользователями | `GET /auth/demo/{persona}` и `GET /api/v1/me` | Отдельные сессии организатора, главы, склада и закупщика |
| Подобрать время и оборудование | `GET /api/v1/rooms`, `/api/v1/equipment`, `/api/v1/calendar`, `/api/v1/bookings` | Ближайшие 30 дней, помещение `hall`, свободный микрофон и позиция УРМ |
| Сохранить черновик | `POST /api/v1/commands/request.create` | Сохранены `id` и `version` |
| Отправить и уточнить ТЗ | Команды `request.submit`, `request.edit` | Обе используют текущие `id` и `version`. Версия увеличивается |
| Принять решение от имени главы | `request.decide` с `decision=approve` | Предыдущая версия получает HTTP 409. Актуальная версия создаёт событие. Повтор решения снова получает HTTP 409 |
| Проверить результат | `/api/v1/calendar` от организатора и `/api/v1/bookings` от склада | Одно событие, `reserved` у микрофона, `awaiting` у оборудования УРМ |
| Проверить ключ организатора | `token.create`, чтение каталога, `token.revoke` | Ключ видит оборудование в области владельца. Закупки закрыты. Чтение после отзыва завершается отказом |

Сценарий создаёт **настоящие записи в демонстрационной БД**. Для осмотра откройте портал и найдите `Практикум по акустике` с суффиксом, напечатанным в терминале. Следующий запуск выбирает другой свободный интервал. Telegram и Authentik для этого сценария не требуются.

Тот же протокол можно использовать из `curl`. В примере ниже команда отправки получает `id` и `version` непосредственно из ответа на создание ещё одного тестового черновика.

```bash
demo_origin=http://127.0.0.1:8090
demo_cookie=$(mktemp)
trap 'rm -f "$demo_cookie"' EXIT
curl --noproxy '*' -fsS -o /dev/null -c "$demo_cookie" "$demo_origin/auth/demo/organizer"
curl --noproxy '*' -fsS -b "$demo_cookie" "$demo_origin/api/v1/rooms"
post_demo() {
  curl --noproxy '*' -fsS -b "$demo_cookie" -H "Origin: $demo_origin" \
    -H 'Content-Type: application/json' --data-binary @- "$demo_origin/api/v1/commands/$1"
}
python3 -c '
import json
from datetime import UTC, datetime, timedelta
start = datetime.now(UTC) + timedelta(days=4)
print(json.dumps({"title": "Проверка из curl", "directions": ["sound"], "room": "hall",
                  "start": start.isoformat(), "end": (start + timedelta(hours=1)).isoformat()}))
' | post_demo request.create | python3 -c '
import json, sys
r = json.load(sys.stdin)
print(json.dumps({"id": r["id"], "version": r["version"]}))
' | post_demo request.submit
```

В `token.create` для ключа только на чтение каталога используются `name`, `operations: []`, `entities: ["equipment"]`, `directions: []`. Секрет из ответа доступен при создании. Клиент передаёт его в `Authorization: Bearer <значение>` и далее учитывает права владельца. В примере секрет остаётся в памяти, затем отзывается в `finally` даже при неуспешной проверке каталога.

## Взять и вернуть оборудование

У персонального ключа должны быть разделы `equipment` и `bookings`, а также соответствующие действия. Для каждой новой записи задайте свой `Idempotency-Key`. При повторе того же запроса сохраните ключ и тело.

| Действие | HTTP | Поля |
|---|---|---|
| Найти микрофон | `GET /api/v1/equipment?q=shure` | Используйте `id` и `version` выбранной позиции. Для конкретного экземпляра возьмите полный идентификатор из `instances` |
| Взять сейчас | `POST /api/v1/commands/stock.take` | `{"item":"ITEM_ID","version":1,"instance":"INSTANCE_ID"}` |
| Запросить личную вещь вручную | `POST /api/v1/commands/stock.ask` | `{"item":"ITEM_ID","version":1}` |
| Забрать по своему одобренному запросу | `POST /api/v1/commands/stock.take` | `{"booking":"BOOKING_ID","version":2}` с текущей версией брони |
| Отозвать свой запрос до выдачи | `POST /api/v1/commands/stock.withdraw` | `{"id":"BOOKING_ID","version":1}` |
| Что у меня | `GET /api/v1/bookings?status=issued` | Выберите строки с `self_service=true`, вашим `owner` из `/api/v1/me` и `carried > 0` |
| Перенести всё с собой в зал | `POST /api/v1/commands/stock.deliver` | `{"room":"hall","loans":[{"id":"BOOKING_ID","version":2}]}` |
| Забрать экземпляр из зала | `POST /api/v1/commands/stock.collect` | `{"id":"BOOKING_ID","version":3,"place":"hall\u007c","instance":"INSTANCE_ID"}` |
| Вернуть всё с рук на склад | `POST /api/v1/commands/stock.give_back` | `{"room":"store","loans":[{"id":"BOOKING_ID","version":4}]}` |
| Вернуть выданное | `POST /api/v1/commands/stock.give_back` | `{"id":"BOOKING_ID","version":2}` с текущей версией выдачи |

Для новой выдачи необязательны `instance`, `place` из ключей `locations` и количество `qty`. Для конкретного экземпляра количество равно одному. Команда выдачи на себя записывает резерв и выдачу в одной транзакции. Выдача бессрочная, `end` в ответе равно `null`. Поле `end` от прежнего клиента игнорируется. Для планирования с датами используйте `stock.reserve`.

Для получения из помещения используйте поля `positions[].pickup` из `GET /api/v1/equipment/{id}`. Добавьте `instance` из этой позиции для поштучного учёта или `qty` для части партии. Передача сразу записывает нового ответственного. Пара `id` и `version` без `place` забирает целиком собственную выдачу. Для возврата всего с рук используйте `room` с признаком `warehouse=true` и актуальный состав `loans`.

Для переноса нужен также раздел `rooms`. В `loans` передавайте весь текущий набор на руках. Поле `event` можно опустить для выбора текущего мероприятия, передать пустую строку для размещения в помещении или указать ID доступного подтверждённого события в этом зале. В карточке события `GET /api/v1/events/{id}/state` поле `delivered` показывает доставленные позиции в пределах прав участника. При конфликте версии или состава сервер откатит перенос и вернёт HTTP 409. Обновите состав и повторите действие.

## Данные источника и очередь импорта

Встроенный демонстрационный адаптер публикует микшер площадки и одно календарное событие. Эти данные формируются локально. Блок `examples/demo-source.yaml` задаёт ключ источника `demo-lab-fixture`, информационный календарный слой и имя секрета вебхука. URL источника пуст.

Для воспроизводимого стенда следующие команды создают отдельную копию конфигурации, ключ и env-файл в `runtime/api-demo`. Требуется PyYAML из `requirements.txt`. Сервисное окружение и конфигурация основной установки остаются в своих файлах.

```bash
python3 ops/init.py --demo
python3 - <<'PY'
import os
from pathlib import Path
import secrets
import yaml

os.umask(0o077)
work = Path('runtime/api-demo')
work.mkdir(parents=True, exist_ok=True)
settings = yaml.safe_load(Path('config/portal.yaml').read_text())
fixture = yaml.safe_load(Path('examples/demo-source.yaml').read_text())
settings.update(sources=fixture['sources'], webhooks={}, mattermost={}, runner_slots=[])
(work / 'portal.yaml').write_text(yaml.safe_dump(settings, allow_unicode=True, sort_keys=False))
key_file = work / 'hook.key'
if not key_file.exists():
    key_file.write_text(secrets.token_urlsafe(32) + '\n')
(work / 'integrations.env').write_text('DEMO_LAB_HOOK_KEY=' + key_file.read_text().strip() + '\n')
PY
# Конфигурация монтируется для чтения пользователем приложения внутри контейнера.
chmod 644 runtime/api-demo/portal.yaml
PORTAL_CONFIG_HOST=./runtime/api-demo/portal.yaml \
INTEGRATION_ENV_FILE=./runtime/api-demo/integrations.env \
TELEGRAM_ENABLED=0 RUNNER_ENABLED=0 \
  docker compose --env-file .env.demo up -d --no-build --force-recreate --wait
python3 examples/cli_demo.py source demo-lab-fixture --wait 20
```

Клиент входит как администратор интеграций и вызывает `source.preview` с `{"id":"demo-lab-fixture"}`. Предпросмотр возвращает счётчики предполагаемых изменений. `source.sync` с тем же телом ставит задание в очередь. При `--wait` клиент ждёт успешную обработку фоновой службой. При повторном запуске полный предпросмотр отмечает две неизменившиеся записи. Инкрементальный импорт с сохранённым курсором возвращает пустой пакет и сохраняет локальные ID обоих объектов. Состояние импорта и `last_success` можно проверить в карточке источника.

## Подписанный вебхук и повтор доставки

```bash
python3 examples/cli_demo.py webhook demo-lab-fixture \
  --secret-file runtime/api-demo/hook.key --replay
```

Запрос идёт на `POST /hooks/sources/demo-lab-fixture` с `Content-Type: application/json`. Первая доставка с новым идентификатором возвращает `{"accepted":true}`. При повторной отправке тех же байтов, идентификатора и подписи ожидается `{"duplicate":true}`. Дополнительно клиент подписывает запрос с новым ID и временем десять минут назад. Ожидается HTTP 403. Допустимое отклонение временной метки составляет 300 секунд.

| Заголовок | Содержание |
|---|---|
| `X-Timestamp` | Текущее Unix-время в секундах как десятичная строка |
| `X-Delivery-Id` | Уникальная строка, например UUID4, сохраняется отправителем для повторной доставки |
| `X-Signature` | `sha256=` и маленькие шестнадцатеричные цифры HMAC-SHA256 |

Для тела `b'{"action":"sync"}'` подпись вычисляется над склейкой `timestamp.encode() + b'.' + delivery.encode() + b'.' + body`. Ключом служит UTF-8 значение `DEMO_LAB_HOOK_KEY`. JSON сериализуют один раз и те же байты передают в HTTP. Повторная сериализация с другими пробелами, кодировкой или переводом строки меняет подпись. В `cli_demo.py` эта операция вынесена в `hook_headers`.

## Результат локальной проверки

Примеры проверены 19 ноября 2026 года на отдельных процессах Uvicorn и фонового исполнителя с временной SQLite. Сценарий заявки прошёл дважды подряд. В обоих случаях устаревшее и повторное решение получили HTTP 409, а склад показал резерв микрофона и ожидание ответа УРМ. Отозванный ключ потерял доступ к каталогу. Полный предпросмотр показал две записи, повторный импорт сохранил обе без изменений. Подписанная доставка была принята один раз, повтор получил `duplicate=true`, запрос с временной меткой десятиминутной давности получил HTTP 403. Отдельно выполнен пример `curl` с созданием и отправкой черновика.
