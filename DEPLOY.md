# TeXgroup · установка на servachok

<a id="update-180"></a>

## Обновление работающего портала с 1.7.2 до 1.8.0

Эти шаги подходят для работающего портала 1.7.2 с запущенной синхронизацией IAM. Для установки нужны один новый образ и миграция 009. Повторный импорт групп не требуется.

### Сборочная машина

Распакуйте архив. В каталоге `texgroup-portal` выполните обе команды по очереди под своей учётной записью Docker Hub.

```bash
sh ops/build-images.sh portal
docker push skabrits/texgroup-portal:1.8.0
```

### Servachok

Выполняйте в Bash от пользователя `texgroup`. Блок проверяет текущую версию, скачивает образ, сохраняет копии БД и .env в закрытой папке, проверяет оглавление дампа и запускает миграцию. Затем Compose обновляет web, worker и подключённый через Compose обработчик Telegram. При ошибке блок останавливается на текущем шаге.

```bash
(
  set -euo pipefail
  umask 077
  cd /home/texgroup/texgroup-portal
  sudo grep -Fx 'PORTAL_IMAGE=skabrits/texgroup-portal:1.7.2' .env
  sudo docker compose config --quiet
  services=$(sudo docker compose config --services)
  apps=(web worker)
  if grep -Fxq telegram <<< "$services"; then
    apps+=(telegram)
  fi
  sudo docker pull skabrits/texgroup-portal:1.8.0

  backup=$(mktemp -d /home/texgroup/before-portal-180.XXXXXXXX)
  echo "Копия БД и .env в $backup"
  sudo cp -p .env "$backup/portal.env"
  sudo docker compose exec -T db pg_dump -U postgres -d texgroup -Fc > "$backup/portal.dump"
  sudo docker compose exec -T db pg_restore -l < "$backup/portal.dump" > "$backup/contents.txt"

  sudo sed -i 's|^PORTAL_IMAGE=skabrits/texgroup-portal:1\.7\.2$|PORTAL_IMAGE=skabrits/texgroup-portal:1.8.0|' .env
  sudo grep -Fx 'PORTAL_IMAGE=skabrits/texgroup-portal:1.8.0' .env
  sudo docker compose run --rm --no-deps --pull never -T migrate
  sudo docker compose up -d --no-deps --no-build --pull never --wait --wait-timeout 180 "${apps[@]}"
  sudo docker compose ps
  sudo docker compose exec -T db psql -U postgres -d texgroup -c 'SELECT space, count(*) FROM wiki_pages GROUP BY space'
)
```

При первом запуске ожидаются 16 строк в `guide` и 11 в `dev`. Откройте портал, обновите вкладку. На рабочем столе появятся **С чего начать** и **Открыть канбан**. Проверьте «Инструкции» и раздел «Разработчикам» с правами главы.

### Если выполнение прервалось

Посмотрите последнюю команду и `sudo docker compose ps -a`. При сбое миграции после замены тега устраните причину и повторите команду `migrate`, затем `up` с нужными сервисами. Повторная миграция сохраняет отредактированные страницы.

Для возврата к предыдущему интерфейсу в каталоге проекта верните через `sudoedit .env` строку `PORTAL_IMAGE=skabrits/texgroup-portal:1.7.2` и выполните `sudo docker compose up -d --no-deps --no-build --wait web worker telegram`. Уберите `telegram`, если этот сервис отсутствует. Миграция 009 добавляет таблицу, которую предыдущая версия игнорирует. Откат интерфейса возможен без восстановления БД.

### Управление после обновления

Для обычного перезапуска используйте `sudo docker compose restart web worker`. Команды мастера `proxy` и `chats` проверяют параметры .env. Для этих команд возьмите обновлённый файл `ops/texgroup-install.py` из архива. Он распознаёт установленную 1.7.2 с обновлённым тегом портала. Запускайте из каталога распакованных исходников на сервере командой `sudo python3 -I ops/texgroup-install.py chats` или `sudo python3 -I ops/texgroup-install.py proxy`.

## Первая установка портала и IAM

Для существующей организации TeXgroup и работающего `/home/texgroup/vault` используйте этот раздел. Публичные адреса Authentik и Vaultwarden уже должны работать на `a.texgroup.duckdns.org` и `v.texgroup.duckdns.org`. Установщик сверяет оба адреса и проверяет прежнее состояние IAM. Для уже запущенного портала с собственными томами см. [обновление](#upgrade-an-active-12x-through-170-portal).

### Сборка и публикация

Распакуйте архив, перейдите в `texgroup-portal` на сборочной машине с архитектурой сервера. Под своей учёткой Docker Hub выполните по очереди, проверяя результат каждой команды.

```bash
docker login
sh ops/build-images.sh all
python3 ops/verify-release.py
sh ops/build-images.sh push-all
```

Первая команда сборки создаёт пять отдельных образов. Проверка разворачивает временный проект с PostgreSQL и тестирует миграции, IAM и восстановление. Публикацию запускает только `push-all`. При необходимости отдельной сборки укажите цель вместо `all` и опубликуйте её командой `docker push` с полным именем образа.

| Цель | Образ на Docker Hub | Назначение |
|---|---|---|
| portal | `skabrits/texgroup-portal:1.8.0` | веб, обработчик, миграции, установщик |
| iam | `skabrits/texgroup-iam:1.7.2` | перенос и сверка прав |
| postgres | `skabrits/texgroup-postgres:16-1.2.0` | отдельная БД портала |
| runner | `skabrits/texgroup-runner:1.7.2` | диспетчер Python-адаптеров |
| adapter | `skabrits/texgroup-adapter:1.2.0` | выполнение одного задания |

### Что подготовить заранее

- На сервере нужны Python 3.10+ со стандартным модулем sqlite3, sudo, Docker Engine с локальным сокетом и Compose v2.24+. Для закрытых образов выполните `sudo docker login`. Установщик использует пользователя `texgroup`. Проект располагается в `/home/texgroup/texgroup-portal`. Скопированные штатные шаблоны 1.7.0, 1.7.1 и 1.7.2 он распознаёт по содержимому. При ручных изменениях сверяйте указанный файл, прежде чем продолжать.
- Настройте HTTPS на `texgroup.duckdns.org` → `192.168.253.73:8080`. Передавайте Host и HTTPS-схему, разрешите вложения до 12 МиБ с запасом на форму. Проверьте с сервера доступ к публичным адресам Authentik, Vaultwarden и портала. Для Telegram достаточно исходящего соединения из Docker.
- Создайте одного отдельного бота в [@BotFather](https://t.me/BotFather) командой `/newbot`. Имя **TeXgroup Portal**, username **texgroup_portal_bot** либо другой свободный вариант на `bot`. Сохраните токен для скрытого ввода в установщике. Мастер настроит меню, Mini App, команды, получение обновлений и личные темы.
- Подготовьте URL своего прокси, доступного из Docker, например `socks5://user:password@proxy.example.org:1080` или `http://proxy.example.org:3128` с поддержкой CONNECT. Специальные символы логина и пароля кодируйте как в URL. Ввод скрыт. Можно ввести `direct` для проверки прямого доступа. Мастер проверит соединение до переключения IAM. При выборе групп нажмите **Enter** для личной переписки. [Как это работает](#telegram)
- Оставьте действующим доступ администратора Authentik. Если прежнему токену IAM не хватает прав на настройку приложения, установщик запросит отдельный API-токен суперпользователя. Создайте его в **Directory → Tokens and App passwords → Create**, выбрав администратора, назначение **API Token** и короткий срок. Установщик использует его в памяти. После успеха отзовите этот временный ключ. Рабочие реквизиты старого IAM нужны для дальнейшей синхронизации.
- Для дополнительных сервисов подготовьте HTTPS-адрес календаря ICS или CalDAV, отдельную папку WebDAV в Nextcloud и пароль приложения, токен бота Mattermost и ID закрытых каналов. Каждый пункт можно пропустить. По умолчанию вложения хранятся в локальном томе, календарь ведётся в портале.

### Одна вставка на servachok

Запускайте из интерактивного Bash. Блок сверяет SHA-256 установщика с версией из архива перед запуском от root.

```bash
(
  set -eu
  img=skabrits/texgroup-portal:1.8.0
  sudo docker pull "$img"
  tmp=$(mktemp)
  trap 'rm -f "$tmp"' EXIT
  sudo docker run --rm --pull never --network none --read-only --cap-drop ALL \
    --entrypoint cat "$img" /app/install/texgroup-install.py > "$tmp"
  echo "4d4ae8a57034acc6d189e17a2b53351924368f6080e39ac4fae41b5a3361eb0d  $tmp" | sha256sum -c -
  sudo install -m 700 -o root -g root "$tmp" /usr/local/sbin/texgroup-install
  sudo python3 -I /usr/local/sbin/texgroup-install
)
```

1. Проверьте сводку мастера. После ввода `texgroup` установщик сохранит исходные параметры и дамп Authentik. Он создаст OIDC-клиент `texgroup` с callback `https://texgroup.duckdns.org/auth/callback`, приложением TeXgroup Portal и штатным ключом RSA, затем отдельную служебную учётку с глобальным правом `authentik_core.view_user`. Оно даёт чтение всех пользователей. Для портала будут подготовлены `.env`, Compose, `config/portal.yaml`, секреты и отдельный PostgreSQL. Вводить адреса и секреты в YAML вручную требуется только для собственных интеграций.
2. Выберите свой номер в списке активных участников. Сверьте план с актуальным каталогом. Ориентир из последнего журнала — 6 групп, 8 коллекций, 5 связанных учёток и 5 приглашений. В приватном окне войдите выбранным пользователем через [портал](https://texgroup.duckdns.org). Оставьте сессию открытой. Выбранный UUID получает управление IAM. Рабочие роли назначаются далее.
3. Для переключения введите показанный код `PLAN`. Установщик проверит действующую веб-сессию, остановит `vault-vw-iam-autosync`, сохранит снимок PostgreSQL портала, согласованную копию SQLite Vaultwarden и каталог IAM. Он проверит UUID групп, `access_all` и актуальность плана. Затем импортирует назначения, проведёт первую сверку, запустит обработчик IAM и подключит бота через long polling. Политика приглашений Google и Mail.ru общая для приложений на этих источниках.
4. Откройте [Центр доступа](https://texgroup.duckdns.org/#/iam). Проверьте «Синхронизировано» и назначения ожидающих во вкладке «Приглашения». В **Группы → Права → Права в портале** выберите роли. Для своего полного рабочего доступа используйте группу с проверенным составом и ролями **Глава техгруппы**, **Доверенный участник**, **Интеграции**. Для обычной самостоятельной выдачи достаточно **Участник команды** и **Доверенный участник**. Можно уточнить отдельные операции. Выдавайте **Администратор доступа** только людям, которые должны распоряжаться всеми правами. Названия зашифрованных коллекций подпишите по UUID. [Матрица ролей и приглашения](docs/iam.md)
5. В **Профиль → Привязать Telegram** откройте бота и подтвердите связь. Проверьте получение сообщения из пробной заявки и ответ из Telegram. В Центре доступа выберите группы **при приглашении**. Допуск по OAuth действует до отзыва. Для секретов пользователь принимает приглашение организации, администратор подтверждает нового участника в разблокированном Vaultwarden, если потребуется. Письмо и его срок зависят от настроек Vaultwarden.
6. Для Python-импорта укажите разрешённые маршруты и загрузите адаптер в **Источники данных**. Для ответов Mattermost добавьте `mattermost_users` после появления учёток в портале. Проверьте доступность ваших внешних сервисов пробным импортом, тестовым вложением и ответом в закрытом канале. [Python и runner](docs/adapters.md) · [WebDAV и Mattermost](docs/optional-services.md) · [Источники](docs/source-config.md)

### Telegram

**По умолчанию достаточно бота и личной переписки.** В Центре доступа выберите группы IAM и права при приглашении. Пользователь входит через OAuth и нажимает **Профиль → Привязать Telegram → Открыть бота**. Ссылка одноразовая, действует пять минут. В Telegram пользователь нажимает «Запустить» и подтверждает имя профиля в течение трёх минут. Портал сохраняет числовой Telegram ID. Ник и телефон вводить не нужно. Если привязка уже открыта, закройте диалог после подтверждения для обновления профиля.

- Заявки получают лично участники с доступом к ним. Кнопки решений зависят от полномочий. В боте доступна очередь по команде `/queue`.
- При первом сообщении по заявке бот создаёт у каждого получателя личную тему, например «Звук · Выпускной». Внутри темы можно писать напрямую, прикладывать фото и документы. Сообщения видны в портале, бот доставляет их организатору и другим привязанным участникам с правом чтения обсуждения. Для ответа от техгруппы нужны права ответа по направлению. Когда личные темы недоступны, используйте функцию Telegram «Ответить» на сообщение бота.
- Для отправки компенсации в карточке нажмите **Отправить в Telegram** и выберите одного привязанного получателя с финансовыми правами. Перед отправкой текста и каждого чека портал повторно проверяет доступ.
- Бот принимает обновления методом `getUpdates` в отдельном сервисе `telegram`. Мастер проверяет `getMe`, отсутствие действующего webhook и получение обновлений. Входящий маршрут `/hooks/telegram` при этом выключен. Сервис хранит в БД обработанные номера обновлений. Telegram хранит ожидающие обновления до 24 часов. [Bot API](https://core.telegram.org/bots/api#getting-updates)

**Сеть.** Сервисы `web`, `worker` и `telegram` читают файл `secrets/telegram_proxy`. Один маршрут обслуживает приём обновлений, сообщения, файлы и создание ссылок. Автоматического перехода на прямое соединение при ошибке прокси нет. Используйте доверенный HTTP CONNECT или SOCKS5 с доступом к `api.telegram.org:443`. Поддерживаются также HTTPS-прокси и `socks5h`. MTProxy предназначен для клиентов Telegram. Для прокси на хосте используйте `host.docker.internal`, если порт слушает на шлюзе Docker и доступен из контейнеров. В контейнере `127.0.0.1` указывает на сам контейнер. Участникам нужен доступ к Telegram на их устройстве. Портал в браузере работает самостоятельно.

Чтобы сменить прокси, запустите команду ниже. После проверки нового маршрута мастер пересоздаст три процесса, которые общаются с Telegram. Если установка прервалась после сохранения бота, задайте новый прокси и продолжите установку без аргументов.

```bash
sudo python3 -I /usr/local/sbin/texgroup-install proxy
```

**Общие обсуждения по желанию.** Закрытая супергруппа нужна, если участники хотят общаться в едином чате Telegram. Группу создаёт человек. Портал создаёт темы. Все участники группы видят её темы, поэтому для разных наборов читателей нужны отдельные группы. Включайте только нужные пункты.

| Номер | Имя для автоопределения | Что появится в чате |
|---|---|---|
| 1 | TeXgroup Заявки | Постоянная тема очереди с кнопками решений |
| 2 | TeXgroup Финансы | Постоянная тема пакетов компенсаций и чеков вместо выбора получателя |
| 3 | TeXgroup Звук | Темы мероприятий по звуку |
| 4 | TeXgroup Свет | Темы мероприятий по свету |
| 5 | TeXgroup Камеры | Темы мероприятий по камерам |
| 6 | TeXgroup Трансляции | Темы мероприятий по трансляциям |
| 7 | TeXgroup Вопросы главе | Темы при обращении к главе |

1. Создайте выделенную приватную супергруппу с темами. В BotFather разрешите добавление бота в группы. Выдайте боту права администратора на приглашения, ограничение участников, управление темами и удаление сообщений. **Бот может исключать обычных участников без действующего доступа.** Проверьте владельца и администраторов в Telegram.
2. В настройках каждой выбранной группы включите **Темы** с аккаунта владельца. При переходе из обычной группы в супергруппу Telegram выдаёт новый ID. Сформировать его из старого ID группы вручную нельзя.
3. Отправьте в каждую группу `/start@texgroup_portal_bot` (подставьте свой username). При первой установке мастер ищет группу по точному названию среди обновлений бота. Если появится запрос, нажмите на **новое сообщение** в нужной группе и выберите **Копировать ссылку**. Вставьте ссылку вида `https://t.me/c/…/…` либо полный ID из Telegram Bot API. Ссылка на приглашение `t.me/+…` для этого не подходит.
4. Если боту не хватает прав, мастер покажет его статус, название группы и ссылку с запрошенными правами. Откройте её в Telegram, выберите именно эту группу и подтвердите назначение. Вручную права доступны в **Управление группой → Администраторы → ваш бот**. Убедитесь, что включены управление темами, удаление сообщений, добавление и блокировка участников. Enter повторит проверку текущей группы. Если открыли другую группу, вставьте ссылку на сообщение из нужной. Во время первой установки мастер учитывает явные уведомления Telegram о смене ID. Сверьте названия и ID в итоговом списке перед подтверждением. Для подключения новых групп после завершения установки выполните команду ниже.

```bash
sudo python3 -I /usr/local/sbin/texgroup-install chats
```

При утверждении нового мероприятия портал создаёт тему в каждом подключённом направлении. Если организатор написал раньше, бот использует уже созданную тему. Для передачи ответа в портал в общей теме нажмите «Ответить» на сообщение бота. Свободная переписка команды остаётся в группе. Заявки с ограниченным кругом читателей идут лично по правам доступа.

В **Профиле** участник нажимает **Вступить → Открыть в Telegram** или **Скопировать ссылку**. Ссылки также приходят после привязки и по команде `/join`. Каждая действует час, новую можно получить в профиле. Участник сам отправляет заявку со связанной учётной записи. Бот проверяет Telegram ID заявителя и актуальные права перед одобрением. Пересылка ссылки сама по себе доступа не даёт. Запрет на добавление в группы другими людьми не мешает этому сценарию. [Ссылки и заявки](https://core.telegram.org/bots/api#createchatinvitelink) · [Темы](https://core.telegram.org/bots/api#createforumtopic)

### Проверка и возобновление

```bash
sudo python3 -I /usr/local/sbin/texgroup-install status
sudo tail -n 60 /home/texgroup/texgroup-portal/runtime/install.log
```

Повторный запуск `sudo python3 -I /usr/local/sbin/texgroup-install` продолжает прерванную установку. После успешной установки эта команда показывает состояние. Аргументы `pause` и `resume` управляют только синхронизацией IAM. Для обычной эксплуатации из каталога проекта используйте `sudo docker compose ps` и `sudo docker compose logs --tail=80 web worker iam runner telegram`. Переменная `COMPOSE_FILE` включает нужные дополнения из `.env`.

При ошибке до записи `portal-mapping.json` установщик пытается вернуть прежний режим и состояние автосинхронизации. Если прерванная операция ещё работает, дождитесь её завершения и повторите запуск. После записи файла оставьте прежнюю синхронизацию выключенной. Для продолжения нужны созданные в процессе объекты Authentik, темы Telegram и каталог `runtime`. Копии в `runtime/before-*` содержат секреты. Храните их закрытыми. Резервные копии вложений Vaultwarden, файлов каталога Authentik и остальной инфраструктуры ведите отдельно.

## Ручное развёртывание и обновление

Следующие разделы описывают самостоятельную настройку, включая первоначальный перенос доменов, и обновление действующей установки. После успешного запуска мастера переходите к эксплуатации.

Use the existing Authentik and Vaultwarden installation. The portal gets its own database. Run commands as `texgroup` in `/home/texgroup/texgroup-portal`. The host scripts use Python 3.10+ standard library, Docker and Compose v2.24+. They invoke `sudo docker` when needed.

| Public address | Host destination |
|---|---|
| https://texgroup.duckdns.org | 192.168.253.73:8080 |
| https://a.texgroup.duckdns.org | 192.168.253.73:9000 |
| https://v.texgroup.duckdns.org | 192.168.253.73:8001 |

You manage DNS, TLS, ingress and the tunnel. Preserve the Host header and HTTPS scheme. Keep both old URLs available through step 6.

## 1. Build and publish on your build machine

Unpack the archive and enter `texgroup-portal`. Build for the CPU architecture of servachok. These commands use Docker Hub.

```bash
sh ops/build-images.sh portal
sh ops/build-images.sh iam
sh ops/build-images.sh postgres
python3 ops/verify-release.py

docker push skabrits/texgroup-portal:1.8.0
docker push skabrits/texgroup-iam:1.7.2
docker push skabrits/texgroup-postgres:16-1.2.0
```

The portal image runs the web, worker and migration commands. The database image includes PostgreSQL 16 and the portal role initializer. All Python dependencies install during the image builds. For the optional adapter sandbox, use `sh ops/build-images.sh adapter` and `docker push skabrits/texgroup-adapter:1.2.0`.

To preview the UI locally after building, run `python3 ops/init.py --demo` and `docker compose --env-file .env.demo up -d --no-build`. Visit http://127.0.0.1:8090 and select **Глава техгруппы → Центр доступа**. The demo uses sample accounts in separate volumes.

### Upgrade an active 1.2.x through 1.7.0 portal

Keep the exact existing project name, volume names, database, login, issuer and client ID in the deployed `.env` for upgrades. New installations use the spelling `texgroup`. Changing an existing Compose project name can select new, empty volumes.

For an active installation build and push the portal and IAM images from step 1. The PostgreSQL image stays at `16-1.2.0`. Run `python3 ops/verify-release.py` using the three local images, or `python3 ops/verify-release.py --pull` after publication. It starts a separate project on a private network with a disposable database, exercises the API and IAM fixtures, applies the schema twice, seeds demo data and verifies a PostgreSQL dump in a second database.

Version 1.7 lets another member pick up equipment from a room. Migration 007 uses the movement history to identify the last handler and marks the built-in room `store` (Аппаратная) as a warehouse by default, including with older YAML. Check **Помещения → Изменить → Склад** for each storage room. Its existing QR now returns all carried items to storage. Where older records contain only shelf counts for several identical units, the upgrade assigns serials within those balances in their original order. Check these split locations against their labels.

Version 1.6 enables open-ended self-service loans. Migration 006 converts open 1.5 loans and unexpired pickup requests. It retains the original return location, existing room moves, closed loans and dated reservations. The previous end is recorded in the audit log. You can remove the obsolete `quick_loan_hours` key from your existing YAML. Older configuration files still load.

Verified team members and warehouse staff get self-service through their role presets. For custom groups enable reading equipment, bookings and rooms plus `stock.take`, `stock.deliver`, `stock.collect` and `stock.give_back` under **Самообслуживание**. Event access enables event selection. For personal equipment the owner needs `stock.consent` and `equipment.autoapprove`. The portal respects manual decisions and explicit opt-outs. See [equipment ownership](docs/iam.md#владелец-и-выдача-оборудования).

Before printing labels check `PUBLIC_URL=https://texgroup.duckdns.org`. Keep the portal response header `Permissions-Policy: camera=(self)` effective on the main page. The scanner and generator ship in the portal image. Test two equipment labels and the hall and warehouse codes through HTTPS on each phone. Have a second participant collect the items in the hall and scan the warehouse code. **Взять по QR** records each pickup, then moves the whole carried set on a room scan. **Поиск по QR** opens the card for review.

Groups initially use their existing role presets. Migration 005 adds local API identities. In **Оборудование**, link the owner of each personal item to a portal account. A previous text-only approval requires confirmation from that owner before the next issue. Existing loans can still be returned. Check shared Telegram routes before starting. Each direction in the same chat must have identical reader roles. Queue and finance each use a dedicated chat.

The invite form uses the domain to choose the OAuth provider. Existing invitations keep their recorded provider. If upgrading directly from 1.2.0, the first sync also applies missing group assignments from invitations saved in that version. Review **Центр доступа → Приглашения** before starting it.

1. In the existing installation run `python3 ops/deploy.py pause`. Preserve a private copy of the directory at `IAM_STATE_PATH`, the old project tree, secrets and `.env`. Use the new `ops/portalctl.py` with the old project to run `python3 ops/portalctl.py backup ../portal-before-1.7` and then `python3 ops/portalctl.py verify ../portal-before-1.7`. The backup briefly stops the portal writers. Keep the IAM state and DB snapshot from this same maintenance window.
2. Copy the new project files into that directory, preserving your `.env`, configuration, `secrets/` and `runtime/`. In the deployed `.env` set `PORTAL_IMAGE=skabrits/texgroup-portal:1.8.0` and `IAM_IMAGE=skabrits/texgroup-iam:1.7.2`.
3. Pull the two published images and start the existing installation with its current mapping.

```bash
sudo docker compose --env-file .env -f compose.yaml -f compose.iam.yaml pull web iam
python3 ops/deploy.py up
python3 ops/deploy.py status
```

Check **Синхронизировано** in the portal and **Проверено в Vaultwarden** beside each active invitation. Test a restricted account before delegating administration. For rollback follow [recovery](docs/deploy.md), restore the matching IAM state and previous IAM image tag with the IAM worker stopped. Reconcile any intervening remote changes before resuming it. Steps 2–6 below cover the initial migration.

## 2. Prepare Authentik

Take a consistent backup of Vaultwarden data and attachments, Authentik PostgreSQL and data, Compose configuration, secrets and `vw-iam-state`. Test independent administrator access to Authentik and Vaultwarden `/admin`.

Serve the **same Authentik instance** at the new URL. If its brand explicitly matches the old domain, add a matching brand for the new host with the same flows. Retain instance secret, users, group IDs, OAuth source slugs, signing keys and subject mode. If passkeys rely on an old host, test alternate access and register the new host before retiring the old one.

Add the following addresses alongside the old redirects. Use the existing Google and Mail.ru applications and the existing Vaultwarden provider. Keep the invitation policy on both source flows.

| Provider | Exact redirect URI |
|---|---|
| Google OAuth client | `https://a.texgroup.duckdns.org/source/oauth/callback/google/` |
| Mail.ru OAuth client, including @vk.com | `https://a.texgroup.duckdns.org/source/oauth/callback/mailru/` |
| Existing Authentik Vaultwarden provider | `https://v.texgroup.duckdns.org/identity/connect/oidc-signin` |
| New Authentik portal provider | `https://texgroup.duckdns.org/auth/callback` |

The UI steps below are the default path. The optional [one-time blueprint](examples/authentik-portal.yaml) is for a fresh portal client on an Authentik installation supporting `must_created`. Review the flow slugs, RSA key name and managed scope identifiers against your installation. Supply the same new, random, single-line client secret without a trailing newline at `/run/secrets/texgroup_portal_oidc` to the Authentik process applying the blueprint and to the portal secret setup in step 4. Validate the example on a test instance first. Successful application creates only the new mapping, provider and application. Check these settings before continuing. [Blueprint states](https://docs.goauthentik.io/customize/blueprints/v1/structure/) · [Blueprint references and secrets](https://docs.goauthentik.io/customize/blueprints/v1/tags/)

Create a **confidential OAuth2/OIDC** portal application and provider. Use slug `texgroup` and client ID `texgroup` or set the generated client ID in `.env`. Choose authorization code, per-provider issuer, stable subject, RSA signing key, strict redirect and include claims in the ID token. Allow the selected administrator and invitees to reach the portal through the normal login flow.

Create an OAuth2 provider scope mapping named `portal_groups` in **Customization → Property mappings**. Attach `openid`, `profile`, `email` and `portal_groups` to the portal provider. Actual roles come from the portal and live UUID membership.

```python
return {"ak_pk": str(request.user.pk), "portal_groups": []}
```

Create a [read-only API account](docs/integrations.md#сервисная-учётная-запись-для-проверки-членства) with access to user profiles and direct group membership including future users. The separate IAM worker uses the existing `vw-iam-state/credentials.json` for administrative API access.

## 3. Change the vault URL first

Copy the project to the server and run the following after your routes for Authentik and Vaultwarden are available.

```bash
cd /home/texgroup/texgroup-portal
python3 ops/check-domains.py
python3 ops/vault-domains.py status
python3 ops/vault-domains.py domain
```

The tool checks the old project, image and Compose settings and installs `/home/texgroup/vault/compose.override.yaml`. It recreates only Vaultwarden. A custom override or unexpected difference stops the change. Use normal `docker compose` inside `~/vault` to load the override. Explicitly selecting just `-f compose.yaml` skips it.

At this stage the vault uses its new public URL and the original Authentik issuer. Verify the URL in `/api/config` and check any overrides in `vw-data/config.json`. Test an existing user in a private window. Confirm the same organization and collections. Update the Vaultwarden application launch URL and client server URLs after syncing. Test Google and Mail.ru on the new Authentik host. To return to the old URLs at this stage run `python3 ops/vault-domains.py original`.

## 4. Preview the migration

Use `docker login` in the Docker context used for pulls if your images are private. Enter the two new secrets at the prompts.

```bash
python3 ops/init.py
python3 ops/init.py --set-secret oidc_client_secret
python3 ops/init.py --set-secret authentik_api_token
```

Check `.env` for the portal client ID, the bind address and the existing Docker network, normally `vault_proxy`. Then run

```bash
python3 ops/deploy.py plan
```

The command pulls your images, prepares the portal database and reads both APIs. It validates the legacy mapping, OAuth policy, user links and collection permissions. It saves a private plan and audit log under `~/vault/vw-iam-state`. The previous worker continues running. If it holds the lock, repeat the plan after that cycle.

Your last snapshot had **6 groups, 8 collections, 5 linked people and 5 invitations**. Two invitations belonged to management board and three to members. Check changes since then. `accessAll=None` means the API hides the flag. Your previous SQLite check found zero on all six groups. Choose your own active Authentik UUID from the list.

## 5. Activate

Substitute the new 16-character plan ID and your UUID.

```bash
python3 ops/deploy.py activate PLAN ADMIN_UUID
python3 ops/deploy.py status
python3 ops/check-domains.py --live
```

Activation checks discovery and read access, starts the portal and stops the identified legacy worker. It saves a private copy of the old IAM state under `runtime/before-iam-PLAN` and recomputes the plan. Only a matching plan can initialize IAM. Failure before writing the portal mapping restarts the old worker if this command stopped it. After handoff keep that worker stopped.

Open **https://texgroup.duckdns.org/#/iam**. Review the counts, first sync and invitations. Existing collection rights are imported. Portal business roles start empty. Your selected UUID can open IAM and grant those roles. [Everyday use and recovery](docs/iam.md)

## 6. Move the vault issuer in a maintenance window

**Changing the issuer affects every existing SSO association.** Vaultwarden identifies an SSO user by issuer and subject. An old link can cause “Existing SSO user with same email”. The portal already uses the new Authentik URL. You can keep the vault at step 3 until ready for the following procedure.

1. Verify the new discovery issuer is `https://a.texgroup.duckdns.org/application/o/vaultwarden/`. Confirm unique matching email, OAuth source and Authentik UUID for each user. Your email scope always reports `email_verified=True`. Check that users cannot substitute another person's address. Keep `SSO_SIGNUPS_MATCH_EMAIL=true` and the invitation gate active.
2. Have a non-owner ready to test. Verify your Vaultwarden admin panel supports unlinking one SSO association and is reachable independently. If unavailable, stay at the domain stage.
3. Pause synchronization and switch issuer.

```bash
python3 ops/deploy.py pause
python3 ops/vault-domains.py issuer
```

4. In `/admin` unlink **only the pilot's SSO association**. Have the pilot sign in immediately via the new issuer. Compare the original user UUID, vault and collection access. Then repeat for each user with an old link. Other linked users may see a login error until their turn. Pending invitations without an SSO association need no relinking. Preserve every user and organization membership.
5. Run `python3 ops/deploy.py up` and `python3 ops/deploy.py status`. Verify an existing vault user, an invited account and denial of an uninvited test account. Retire old callbacks and hosts after all dependent applications have moved.

**Recovery** · `python3 ops/vault-domains.py domain` restores the old issuer on the new vault URL. Anyone already linked to the new issuer needs individual relinking back. Resume the IAM worker after verifying access.

[Vaultwarden SSO account handling](https://github.com/dani-garcia/vaultwarden/wiki/Enabling-SSO-support-using-OpenId-Connect#account-and-email-handling) · [Per-user SSO unlink](https://github.com/dani-garcia/vaultwarden/blob/main/src/api/admin.rs) · [Authentik provider](https://docs.goauthentik.io/add-secure-apps/providers/oauth2/) · [Google callbacks](https://docs.goauthentik.io/users-sources/sources/social-logins/google/cloud/)
