#!/usr/bin/env python3
"""Проверить сценарий портала через локальный HTTP API. Требуется Python 3.11+."""

import argparse
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import getpass
import hashlib
import hmac
from http.cookiejar import CookieJar
import json
from pathlib import Path
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import (
    HTTPCookieProcessor, HTTPRedirectHandler, ProxyHandler, Request, build_opener,
)
from uuid import uuid4


class DemoError(Exception):
    """Ошибка, которую можно показать пользователю без вывода секретов."""


class StopRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@dataclass
class Response:
    status: int
    data: object

    def expect(self, *codes):
        if self.status not in codes:
            detail = self.data.get('detail', '') if isinstance(self.data, dict) else ''
            if not isinstance(detail, str):
                detail = 'Получен неожиданный формат ответа'
            raise DemoError(f'HTTP {self.status}, ожидали {codes}. {detail}')
        return self.data


class Portal:
    def __init__(self, port, token=None):
        self.port = port
        self.origin = f'http://127.0.0.1:{port}'
        self.token = token
        self.http = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()), StopRedirects())

    def request(self, method, path, *, fields=None, raw=None, headers=None):
        values = {'Accept': 'application/json', **(headers or {})}
        if method == 'POST':
            values.update({'Origin': self.origin, 'Content-Type': 'application/json'})
        if self.token:
            values['Authorization'] = 'Bearer ' + self.token
        if fields is not None:
            raw = json.dumps(fields, ensure_ascii=False).encode('utf-8')
        request = Request(self.origin + path, data=raw, headers=values, method=method)
        try:
            try:
                response = self.http.open(request, timeout=15)
            except HTTPError as exc:
                response = exc
            with response:
                body = response.read()
                try:
                    data = json.loads(body) if body else None
                except (UnicodeError, ValueError):
                    data = None
                return Response(response.status, data)
        except (URLError, TimeoutError, ConnectionError):
            raise DemoError(f'Не удалось подключиться к {self.origin}. Проверьте порт стенда.') from None

    def get(self, path, query=None):
        if query:
            path += '?' + urlencode(query)
        return self.request('GET', path).expect(200)

    def login(self, persona):
        self.request('GET', '/auth/demo/' + persona).expect(200, 302, 303, 307)
        return self.get('/api/v1/me')

    def command(self, action, payload, expected=(200, 201, 202)):
        return self.request('POST', '/api/v1/commands/' + action, fields=payload).expect(*expected)

    def rows(self, kind):
        return self.get('/api/v1/' + kind)


def require(value, message):
    if not value:
        raise DemoError(message)
    return value


def utc(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00')).astimezone(UTC)


def pick(rows, test, message):
    return require(next((r for r in rows if test(r)), None), message)


def free_slot(organizer, store, room, items):
    first = datetime.now(UTC).replace(hour=9, minute=0, second=0, microsecond=0) + timedelta(days=1)
    last = first + timedelta(days=30)
    calendar = organizer.get('/api/v1/calendar', {'start': first.isoformat(), 'end': last.isoformat()})
    busy = [(utc(e['start']), utc(e['end'])) for e in calendar if e['room'] == room]
    for b in store.rows('bookings'):
        if b.get('item') in items and b['status'] in {'reserved', 'awaiting', 'issued'}:
            busy.append((utc(b['start']), utc(b['end'])))
    for offset in range(30):
        for hour in range(8):
            start = first + timedelta(days=offset, hours=hour)
            end = start + timedelta(minutes=45)
            if all(end <= occupied_from or start >= occupied_to for occupied_from, occupied_to in busy):
                return start.isoformat(), end.isoformat()
    raise DemoError('В тестовом месяце нет свободного слота для помещения и оборудования.')


def read_key(port, owner, marker, item_id):
    created = owner.command('token.create', {'name': 'Демонстрация ' + marker,
        'operations': [], 'entities': ['equipment'], 'directions': []})
    key = created['token']
    key_id = created['id']
    limited = Portal(port, key)
    try:
        items = limited.rows('equipment')
        row = pick(items, lambda item: item['id'] == item_id, 'Ключ не видит запрошенный микрофон.')
        require('inventory' not in row and 'shelf' not in row, 'В каталоге организатора видны складские данные.')
        # Закрытая коллекция имеет право вернуть пустую выдачу или явный отказ.
        result = limited.request('GET', '/api/v1/purchases')
        result.expect(200, 403)
        require(result.status == 403 or result.data == [], 'Ключ видит закупки за пределами области.')
    finally:
        owner.command('token.revoke', {'id': key_id})
    limited.request('GET', '/api/v1/equipment').expect(401, 403)
    print('Ключ прочитал каталог. После отзыва доступ закрыт.')


def scenario(port):
    organizer, chief, store, finance = [Portal(port) for _ in range(4)]
    for api, persona in ((organizer, 'organizer'), (chief, 'chief'), (store, 'store'), (finance, 'finance')):
        profile = api.login(persona)
        print(f'{persona} — {profile["name"]}')
    finance.rows('purchases')
    rooms = organizer.rows('rooms')
    room = pick(rooms, lambda r: r['id'] == 'hall', 'Нет помещения hall. Проверьте загрузку демонстрационных данных.')
    items = organizer.rows('equipment')
    mic = pick(items, lambda r: r.get('category') == 'free' and 'микрофон' in r['title'].casefold(),
               'В демонстрационном каталоге нужен микрофон со свободной выдачей.')
    urm = pick(items, lambda r: r.get('category') == 'urm', 'В демонстрационном каталоге нужна позиция УРМ.')
    start, end = free_slot(organizer, store, room['id'], {mic['id'], urm['id']})
    marker = uuid4().hex[:8]
    proposal = {'title': 'Практикум по акустике · ' + marker, 'description': 'ТЗ: один докладчик и запись звука.',
        'contacts': 'Организатор демонстрации', 'room': room['id'], 'start': start, 'end': end,
        'directions': ['sound'], 'equipment': [{'item': mic['id'], 'qty': 1, 'note': 'Для докладчика'},
                                             {'item': urm['id'], 'qty': 1, 'note': 'Потребуется подтверждение УРМ'}]}
    draft = organizer.command('request.create', proposal)
    request_id = draft['id']
    submitted = organizer.command('request.submit', {'id': request_id, 'version': draft['version']})
    edited = organizer.command('request.edit', {'id': request_id, 'version': submitted['version'],
                                                  'description': 'ТЗ уточнено: нужна также запись вопросов.'})
    decision = {'id': request_id, 'version': submitted['version'], 'decision': 'approve'}
    chief.command('request.decide', decision, expected=(409,))
    decision['version'] = edited['version']
    approved = chief.command('request.decide', decision)
    require(approved['status'] == 'approved', 'Заявка не получила статус approved.')
    chief.command('request.decide', decision, expected=(409,))
    calendar = organizer.get('/api/v1/calendar', {'start': start, 'end': end})
    found = [e for e in calendar if e['project'] == request_id and e['id'] == approved['event']]
    require(len(found) == 1, 'В календаре должно появиться одно подтверждённое событие.')
    bookings = {b['item']: b for b in store.rows('bookings') if b['project'] == request_id}
    require(bookings.get(mic['id'], {}).get('status') == 'reserved', 'Для микрофона ожидается резерв.')
    require(bookings.get(urm['id'], {}).get('status') == 'awaiting', 'Для позиции УРМ ожидается согласование.')
    print(f'Заявка {request_id}, утверждена версия {edited["version"]}. Событие {found[0]["title"]}.')
    print('Устаревшее и повторное решения получили HTTP 409. Склад подтвердил два разных статуса.')
    read_key(port, organizer, marker, mic['id'])


def demo_source(admin, source_id):
    record = pick(admin.rows('sources'), lambda r: r['id'] == source_id, 'Такой источник не найден.')
    require(record.get('adapter') == 'demo' and not record.get('url'),
            'Выберите встроенный демонстрационный источник с пустым URL.')
    return record


def source(port, source_id, wait):
    admin = Portal(port)
    admin.login('integrator')
    before = demo_source(admin, source_id)
    payload = {'id': source_id}
    preview = admin.command('source.preview', payload)
    print('Предпросмотр:', json.dumps(preview['counts'], ensure_ascii=False))
    result = admin.command('source.sync', payload)
    require(result['status'] == 'queued', 'Обновление не попало в очередь.')
    print('Обновление поставлено в очередь.')
    if wait:
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            row = demo_source(admin, source_id)
            if row['version'] > before['version']:
                require(not row.get('last_error'), 'Исполнитель сообщил об ошибке. См. карточку источника.')
                if row.get('last_success'):
                    print('Синхронизация:', row['last_success'], json.dumps(row.get('last_counts', {})))
                    return
            time.sleep(0.25)
        raise DemoError('Истекло ожидание. Проверьте, работает ли фоновый исполнитель demo.')


def hook_headers(secret, delivery, timestamp, body):
    signed = timestamp.encode('ascii') + b'.' + delivery.encode('ascii') + b'.' + body
    signature = hmac.new(secret.encode('utf-8'), signed, hashlib.sha256).hexdigest()
    return {'X-Timestamp': timestamp, 'X-Delivery-Id': delivery, 'X-Signature': 'sha256=' + signature}


def webhook(api, source_id, secret_file, replay):
    api.login('integrator')
    demo_source(api, source_id)
    # У подписанной доставки собственная авторизация, без cookie интегратора.
    signed_client = Portal(api.port)
    if secret_file:
        secret = secret_file.read_text().rstrip('\r\n')
    else:
        require(sys.stdin.isatty(), 'Для неинтерактивного запуска укажите --secret-file.')
        secret = getpass.getpass('Секрет входящего вебхука демонстрационного источника: ')
    require(secret, 'Укажите секрет своего тестового источника.')
    body = b'{"action":"sync"}'
    delivery = str(uuid4())
    headers = hook_headers(secret, delivery, str(int(time.time())), body)
    path = '/hooks/sources/' + quote(source_id, safe='')
    result = signed_client.request('POST', path, raw=body, headers=headers)
    accepted = result.expect(200, 201, 202)
    require(accepted.get('accepted') is True, 'Вебхук не подтвердил новую доставку.')
    print(f'Доставка {delivery}: HTTP {result.status}.')
    if replay:
        repeat = signed_client.request('POST', path, raw=body, headers=headers)
        data = repeat.expect(200, 202)
        require(data.get('duplicate') is True, 'Повтор должен вернуть duplicate=true.')
        print(f'Повтор той же доставки: HTTP {repeat.status}, duplicate=true.')
        old_headers = hook_headers(secret, str(uuid4()), str(int(time.time()) - 600), body)
        signed_client.request('POST', path, raw=body, headers=old_headers).expect(403)
        print('Доставка с действительной подписью десятиминутной давности получила HTTP 403.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8090, help='HTTP-порт 127.0.0.1 (по умолчанию 8090)')
    commands = parser.add_subparsers(dest='mode', required=True)
    commands.add_parser('scenario', help='создать и утвердить тестовую заявку')
    sync = commands.add_parser('source', help='проверить и обновить локальный демоисточник')
    sync.add_argument('source_id')
    sync.add_argument('--wait', type=int, default=0, metavar='СЕКУНДЫ', help='дождаться фонового обновления')
    hook = commands.add_parser('webhook', help='передать подписанный запрос обновления')
    hook.add_argument('source_id')
    hook.add_argument('--secret-file', type=Path, help='файл секрета, иначе скрытый ввод с терминала')
    hook.add_argument('--replay', action='store_true', help='проверить повтор и отказ для просроченной доставки')
    args = parser.parse_args()
    require(1 <= args.port <= 65535, 'Номер порта должен быть между 1 и 65535.')
    api = Portal(args.port)
    public = api.get('/api/v1/public')
    require(isinstance(public, dict) and public.get('demo') is True, 'Ожидается локальный портал в режиме demo.')
    if args.mode == 'scenario':
        scenario(args.port)
    elif args.mode == 'source':
        require(0 <= args.wait <= 300, 'Допустимое ожидание от 0 до 300 секунд.')
        source(args.port, args.source_id, args.wait)
    else:
        webhook(api, args.source_id, args.secret_file, args.replay)


if __name__ == '__main__':
    try:
        main()
    except (DemoError, OSError, KeyError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
