# Подключение Authentik и Telegram

Для рабочей установки TeXgroup используйте [сценарий перехода](../DEPLOY.md). При PORTAL_IAM=1 права назначаются в Центре доступа. Вход работает через отдельный OIDC-клиент Authentik. Администратор установки задаётся через UUID при активации.

## 1. Отдельная конфигурация с внешним управлением ролями

Далее до раздела о сервисной учётной записи описан режим PORTAL_IAM=0 для автономной установки.

1. В `config/portal.yaml` выберите названия групп для главы, направлений, организаторов, склада и закупок. Отдельно выберите группу проверенных участников и группы выдачи конкретных разрешений. В Authentik откройте **Directory → Groups** и заведите недостающие группы. Назначайте эти группы пользователям напрямую. Так OIDC при входе и последующее чтение через API увидят одинаковое членство.
2. В **Customization → Property Mappings → New Property Mapping** выберите **OAuth2 Provider Scope Mapping**. Укажите имя `TeXgroup • portal_groups`, scope name `portal_groups`. Выражение для Authentik начиная с 2026.2 приведено ниже. Сохраните mapping. В YAML имя claim должно совпадать с `auth.groups_claim`.

   ```python
   return {
       "portal_groups": [group.name for group in request.user.groups.all()],
       "ak_pk": str(request.user.pk),
   }
   ```

   Если установлен более старый релиз, проверьте выражение на тестовом пользователе с двумя прямыми группами. До переименования этой связи в 2026.2 использовалось `request.user.ak_groups.all()`. Отдельное поле `portal_groups` исключает совпадение со стандартным полем `groups` из scope `profile`. `all_groups()` включает родительские группы, а `groups_obj` административного API содержит прямые. [Свойства пользователя](https://docs.goauthentik.io/users-sources/user/user_ref/) · [Изменение в 2026.2](https://docs.goauthentik.io/releases/2026.2/) · [Scope mappings](https://docs.goauthentik.io/add-secure-apps/providers/property-mappings/)

3. В **Applications → Applications → New Application** создайте приложение `Портал техгруппы`, slug `texgroup`. Выберите **OAuth2/OIDC**, тип клиента **Confidential**, отдельные Client ID и Client secret. Создаётся новая пара приложения и провайдера. В полях authorization/invalidation flow выберите действующие штатные flows, подходящие для обычного входа и завершения сессии. Достаточно сослаться на них в новом провайдере. В Vaultwarden и Fusion продолжат работать их собственные привязки. [Создание провайдера](https://docs.goauthentik.io/add-secure-apps/providers/oauth2/create-oauth2-provider/)
4. Выставьте параметры нового провайдера.

   | Поле | Значение |
   |---|---|
   | Redirect URIs/Origins | `Strict` и ровно `https://texgroup.duckdns.org/auth/callback` |
   | Issuer mode | Отдельный issuer на основе slug приложения |
   | Signing key | Пара сертификат/ключ RSA для подписи RS256. Публичный ключ должен появиться в JWKS |
   | Scopes | `openid`, `profile`, `email`, `portal_groups` |
   | Include claims in id_token | Включено |
   | Subject mode | Стабильный непрозрачный идентификатор, например хеш ID пользователя. Сохраните это значение при обновлениях |
   | Grant types, если в вашей версии есть выбор | Authorization code. Портал передаёт PKCE S256 |

   Сохраните Application и Provider. При slug `texgroup` рабочий issuer будет `https://a.texgroup.duckdns.org/application/o/texgroup/`. Тестовой паре на той же установке дайте другой slug, например `texgroup-test`, и укажите соответствующий issuer на тестовом портале. Discovery доступен по адресу `<issuer>.well-known/openid-configuration`, включая завершающий `/` в самом issuer. Поле `issuer` в его JSON должно совпасть с настройкой портала посимвольно. [Issuer, endpoints и подпись](https://docs.goauthentik.io/add-secure-apps/providers/oauth2/)

5. В новой **Application → Policy / Group / User Bindings** задайте доступ группам портала. При наличии нескольких альтернативных групп учитывайте режим `Any`/`All`. Для внешнего организатора назначайте группу организаторов после приглашения. Если уже настроен enrollment по приглашению, используйте его и укажите организаторскую группу явно. Для отдельного enrollment-процесса создайте собственный flow с Invitation stage (обязательный действительный токен) и User Write stage с `Create users group` для организаторов. Первое приглашение ограничьте этим flow, сроком и одним использованием. Сотрудник, который проверяет участников, получает право управления членством конкретной группы доверия в Authentik. [Приглашения](https://docs.goauthentik.io/users-sources/user/invitations/) · [Права на управление группой](https://docs.goauthentik.io/users-sources/groups/manage_groups/)
6. В корне проекта выполните `python3 ops/init.py`. В созданном `.env` установите `APP_MODE=production`, `PUBLIC_URL=https://texgroup.duckdns.org`, `OIDC_ISSUER` и `OIDC_CLIENT_ID` из новой пары. Введите Client secret через `python3 ops/init.py --set-secret oidc_client_secret`. Для тестового Authentik также используйте режим `production`, чтобы запросы действительно проходили через OIDC. Режим `demo` предназначен для встроенных фиктивных пользователей. При обычном входе браузер посещает `/auth/login`, затем Authentik возвращает код на `/auth/callback`. Портал идентифицирует человека парой `iss` и `sub`. Числовое значение `ak_pk` нужно только для чтения актуальной записи каталога. Адрес почты служит контактным атрибутом.

### Сервисная учётная запись для проверки членства

1. В **Directory → Users** создайте отдельную service account `texgroup-membership-reader`. В **Directory → Roles** создайте роль для чтения. Назначьте ей `Can view User` (`authentik_core.view_user`) для записей пользователей портала. Если количество пользователей и приглашений требует глобального охвата, выдайте это разрешение через **Permissions → Assigned global permissions** и учтите, что такой токен позволяет прочитать атрибуты всех пользователей каталога. Назначьте роль service account.
2. В **Directory → Tokens and App passwords → Create** выберите эту service account, уникальный идентификатор и intent **API Token**. В корне проекта выполните `python3 ops/init.py --set-secret authentik_api_token` и введите этот ключ. При ротации сначала проверьте новый ключ на тестовой записи, затем замените секрет у веб-процесса и фонового исполнителя и отзовите прежний ключ. [Service accounts и типы токенов](https://docs.goauthentik.io/users-sources/user/account-types/service-accounts) · [Права Authentik](https://docs.goauthentik.io/users-sources/access-control/manage_permissions/)
3. Откройте карточку тестового пользователя и возьмите его числовой PK. Следующая команда выполняется в интерактивном терминале. Она выводит только признаки, от которых зависит доступ. Укажите адрес тестового Authentik и PK.

   ```bash
   python3 - 'https://a.texgroup.duckdns.org' 42 <<'PY'
   import getpass, json, sys, urllib.request
   base, pk = sys.argv[1:]
   secret = getpass.getpass('Ключ чтения каталога: ')
   url = f'{base.rstrip("/")}/api/v3/core/users/{int(pk)}/?include_groups=true'
   request = urllib.request.Request(url, headers={'Authorization': 'Bearer ' + secret})
   with urllib.request.urlopen(request, timeout=8) as response:
       user = json.load(response)
   print('PK:', user['pk'], '| активен:', user['is_active'], '| тип:', user['type'])
   print('Прямые группы:', [g['name'] for g in user['groups_obj']])
   PY
   ```

   В режиме PORTAL_IAM=1 проверьте UUID учётной записи и прямых групп. Для режима PORTAL_IAM=0 сравните имена и регистр с YAML. В образце `auth.membership_ttl: 60` допускает минуту кеширования чтения. Для защищённых действий портал запрашивает актуальное членство. Для человека ожидается `internal` или `external`. Служебные типы Authentik — `service_account` и `internal_service_account`. Список `groups_obj` из нуля элементов означает отсутствие прямых групп. Ошибка доступа или связи, отключённый пользователь или неполный ответ каталога препятствуют подтверждению полномочий. При проверке отзыва удалите человека из группы доверия, оставив группу направления, затем используйте его уже открытую веб-сессию и старую кнопку в Telegram. Он должен сохранить предусмотренное для направления чтение и получить отказ при попытке решения. [Чтение пользователя](https://api.goauthentik.io/reference/core-users-retrieve/) · [Реализация groups_obj](https://github.com/goauthentik/authentik/blob/main/authentik/core/api/users.py)

В карточке Vaultwarden на дашборде укажите URL установленного web vault. Открытие карточки запускает обычный вход Vaultwarden через его собственный issuer `…/application/o/vaultwarden/`. Пароль хранилища и расшифрованное содержимое доступны в клиенте Vaultwarden. Текущие SSO-only, запрет регистрации и сопоставление существующих учётных записей по почте остаются настройками Vaultwarden. [Настройки SSO Vaultwarden](https://github.com/dani-garcia/vaultwarden/wiki/Enabling-SSO-support-using-OpenId-Connect)

## 2. Telegram

Для первой установки TeXgroup используйте [мастер, личные темы и прокси](../DEPLOY.md#telegram). В комплекте 1.7.2 мастер включает `compose.telegram.yaml` и запускает один сервис получения обновлений через `getUpdates`. Параметры подключения вводятся на сервере. Дальнейшие команды этого раздела относятся к самостоятельному запуску через webhook. Telegram допускает один способ приёма обновлений на бота.

### Ручная настройка webhook для отдельного стенда

1. В **@BotFather → /newbot** создайте тестового бота. В `.env` укажите `BOT_NAME` без `@`. Выполните `python3 ops/init.py --set-secret bot_token` и введите токен. Секрет вебхука уже создан командой инициализации в `${SECRETS_DIR}/telegram_webhook_secret` (по умолчанию `./secrets/telegram_webhook_secret`). Для Mini App через **@BotFather → /setmenubutton** выберите бота и укажите внешний HTTPS-адрес портала. Для рабочей установки заведите отдельного бота.
2. Выделите приватную форум-супергруппу с постоянной темой «Заявки» и отдельный закрытый чат для компенсаций. Для каждого направления и общих вопросов главе подготовьте приватные форум-супергруппы. Общая группа разрешена для направлений с одинаковым набором групп `members` и `leads` после исключения роли главы. Портал проверяет это при загрузке YAML. Темы видны членам всей супергруппы. Для разного состава на отдельных мероприятиях отметьте читателей в форме новой заявки. Такие диалоги остаются в портале, бот использует личную доставку. [Темы Telegram](https://core.telegram.org/api/forum)
3. Добавьте бота администратором в каждый из его маршрутов и выдайте права по таблице. От обычных участников для работы с порталом администраторские права не требуются.

   | Операция | Право бота |
   |---|---|
   | Создание и управление темами | `can_manage_topics` |
   | Удаление темы со всеми сообщениями | `can_delete_messages` |
   | Создание приглашений и одобрение вступления | `can_invite_users` |
   | Исключение обычного участника при отзыве | `can_restrict_members` |

   `closeForumTopic` закрывает тему для обсуждения, `reopenForumTopic` открывает её, `deleteForumTopic` удаляет вместе с сообщениями. У автора темы есть исключение для некоторых операций управления собственной темой. Для принятой политики удаления боту всё равно требуется `can_delete_messages`. Права владельца и администраторов групп контролирует владелец в Telegram. [Методы Bot API](https://core.telegram.org/bots/api#deleteforumtopic)

4. Запишите реальные `chat_id` групп и `message_thread_id` постоянных тем в соответствующие поля `config/portal.yaml`. На тестовом боте без действующего webhook можно послать команду в нужной теме и посмотреть в результате `getUpdates` поля `message.chat.id` и `message.message_thread_id`. Динамические темы мероприятий создаёт бот. В настройках Telegram включите показ истории новым участникам, где он доступен. Администратор может перепроверить флаг `result.has_visible_history` ответа `getChat`. Окончательная проверка — вход нового аккаунта в каждую целевую группу и чтение ранее отправленного тестового сообщения. [ChatFullInfo](https://core.telegram.org/bots/api#chatfullinfo)
   Подставьте свои значения в этот блок `config/portal.yaml`.

   ```yaml
   telegram:
     queue_chat: -1000000000001
     queue_thread: 31
     finance_chat: -1000000000002
     finance_thread: 54
     routes:
       sound: -1000000000003
       light: -1000000000004
       cameras: -1000000000005
       stream: -1000000000006
       general: -1000000000007
   ```

5. Установите `TELEGRAM_ENABLED=1` в `.env`, пересоздайте процессы `docker compose up -d --force-recreate web worker` и проверьте, что reverse proxy передаёт POST на `/hooks/telegram` и сохраняет `X-Telegram-Bot-Api-Secret-Token`. Для регистрации webhook можно выполнить следующую команду. Она обращается к Telegram только при запуске администратором и выводит адрес подписки и длину очереди входящих обновлений. Введите те же токен и секрет, что заданы тестовому порталу.

   ```bash
   python3 - 'https://texgroup.duckdns.org' <<'PY'
   import getpass, json, sys, urllib.error, urllib.request
   public_url = sys.argv[1].rstrip('/') + '/hooks/telegram'
   token = getpass.getpass('Токен бота: ')
   webhook_secret = getpass.getpass('Секрет вебхука: ')
   def call(method, body):
       url = f'https://api.telegram.org/bot{token}/{method}'
       req = urllib.request.Request(url, json.dumps(body).encode(),
                                    {'Content-Type': 'application/json'})
       try:
           with urllib.request.urlopen(req, timeout=15) as response:
               answer = json.load(response)
       except urllib.error.HTTPError as exc:
           raise SystemExit(f'{method}: HTTP {exc.code}') from None
       if not answer.get('ok'):
           raise SystemExit(f'{method}: получен отказ')
       return answer['result']
   call('setWebhook', {'url': public_url, 'secret_token': webhook_secret,
                        'allowed_updates': ['message', 'callback_query', 'chat_join_request',
                                            'my_chat_member', 'chat_member']})
   info = call('getWebhookInfo', {})
   print('Webhook:', info['url'], '| ожидают:', info['pending_update_count'])
   PY
   ```

   Зарегистрированный webhook и long polling `getUpdates` исключают друг друга. Перенос webhook действующего бота на новый адрес переключает весь поток входящих сообщений. Контролируйте `last_error_date` и `last_error_message` в `getWebhookInfo`, если растёт очередь. [setWebhook и getWebhookInfo](https://core.telegram.org/bots/api#setwebhook)

6. Войдите через Authentik, создайте одноразовую ссылку в профиле и подтвердите привязку в личном чате бота. Он пришлёт ссылки для доступных групп с запросом на вступление. Каждая ссылка в Telegram действует час. Чтобы получить новые, отправьте боту `/join` в личном чате. Разрешение OAuth в Центре доступа действует до отзыва. Перед выдачей ссылки и одобрением вступления сервер проверяет привязку и текущие права. Проверьте вход новичка, видимость истории и удаление участника после отзыва. [Создание ссылки](https://core.telegram.org/bots/api#createchatinvitelink) · [Заявки на вступление](https://core.telegram.org/bots/api#approvechatjoinrequest)

7. В личном чате проверьте `/consent` для согласования выдачи собственной вещи, `/messages` для переписки и `/docs` для документов. Для входа Mini App передаёт оригинальный `initData` со свежей подписью. Проверьте отвязку в профиле и повторный доступ по старой сессии. [Проверка Mini App](https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app)

## 3. Приёмка на стенде с внешними сервисами

| Действие | Наблюдаемый результат |
|---|---|
| Войти двумя тестовыми учётными записями, проверить `iss`, выбранные группы и дашборд | Свой профиль и разрешённые сервисы у каждой записи |
| Снять группу доверия, сохранив направление, и нажать старую кнопку из уже открытого Telegram | Отказ, прежняя версия заявки, отсутствие сообщения организатору |
| Поочерёдно попробовать кнопку и ответ из темы новичком, участником с правом ответа и участником с правом решения | Отправку получает только адресованный и разрешённый ответ. Одобрение доступно только проверенному человеку с правом решения |
| Отозвать группу направления и затем отключить учётную запись в Authentik | Потеря соответствующего доступа в старой сессии, привязке и личном токене. В закрытой группе проверить удаление обычного участника |
| Остановить доступ тестового портала к API членства и повторить изменение | Отказ до создания бизнес-записи и внешней доставки |
| Проверить одноразовую привязку, отвязку и вход из Mini App в целевых клиентах | Правильный владелец, отказ для просроченных или отозванных данных |
| Добавить нового участника, проверить историю и увидеть состояние темы после архивации, восстановления и удаления тестового события | Каждая супергруппа имеет ожидаемый круг читателей. Закрытие и удаление тем соответствуют действиям в портале |
| Проверить размер, видимость, загрузку чека и доставку пакета в отдельный тестовый финансовый чат | Доступ к чеку только у уполномоченных, один отправленный экземпляр каждой части |

Доступ к прошлым сообщениям в клиенте Telegram, членство администратора и полученные пользователем личные копии контролируются Telegram. Подтвердите настройку истории и работу отзыва в тех клиентах и группах, которыми фактически будет пользоваться техгруппа.
