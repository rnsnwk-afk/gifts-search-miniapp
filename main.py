import argparse
import asyncio
import html
import json
import logging
import os
import sqlite3
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import aiohttp
from dotenv import load_dotenv
from telethon import TelegramClient, events, functions, errors

load_dotenv()
log = logging.getLogger('tracker')
MSK = ZoneInfo('Europe/Moscow')


def active(now=None):
    return True  # Search is available around the clock; demand and freeze gates still apply.


class Store:
    def __init__(self, path='tracker.db'):
        self.db = sqlite3.connect(path)
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS collections(id INTEGER PRIMARY KEY, title TEXT, topic INTEGER, ready INTEGER DEFAULT 0, enabled INTEGER DEFAULT 1);
        CREATE TABLE IF NOT EXISTS seen(collection INTEGER, slug TEXT, PRIMARY KEY(collection,slug));
        CREATE TABLE IF NOT EXISTS queue(id INTEGER PRIMARY KEY, collection INTEGER, slug TEXT, payload TEXT, owner TEXT, sent INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS price_alerts(id INTEGER PRIMARY KEY, slug TEXT, payload TEXT, owner TEXT, sent INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value REAL);
        CREATE TABLE IF NOT EXISTS nft_cursors(prefix TEXT PRIMARY KEY COLLATE NOCASE, next_number INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS nft_published(slug TEXT PRIMARY KEY COLLATE NOCASE);
        CREATE TABLE IF NOT EXISTS price_topics(bucket TEXT PRIMARY KEY, topic INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS request_metrics(day TEXT, name TEXT, value INTEGER NOT NULL,
          PRIMARY KEY(day,name));
        CREATE TABLE IF NOT EXISTS owner_checks(scope TEXT, owner_id INTEGER, allowed INTEGER,
          reason TEXT, expires REAL, PRIMARY KEY(scope,owner_id));
        CREATE TABLE IF NOT EXISTS market_scan_state(collection INTEGER PRIMARY KEY,
          full_offset TEXT, last_full_at REAL NOT NULL DEFAULT 0, fast_offset TEXT);
        ''')
        if 'priority' not in {r[1] for r in self.db.execute('PRAGMA table_info(queue)')}:
            self.db.execute('ALTER TABLE queue ADD COLUMN priority INTEGER DEFAULT 1')
            self.db.commit()
        if 'owner_id' not in {r[1] for r in self.db.execute('PRAGMA table_info(queue)')}:
            with self.db:
                self.db.execute('ALTER TABLE queue ADD COLUMN owner_id INTEGER')
                self.db.execute("UPDATE queue SET owner_id=json_extract(payload,'$.tg_owner_id') WHERE json_valid(payload)")
        self.db.execute('CREATE INDEX IF NOT EXISTS queue_owner_pending ON queue(owner_id,sent)')
        if 'fast_offset' not in {r[1] for r in self.db.execute('PRAGMA table_info(market_scan_state)')}:
            self.db.execute('ALTER TABLE market_scan_state ADD COLUMN fast_offset TEXT')
        self.db.commit()

    def bump(self, name, amount=1):
        if not amount:
            return
        day = datetime.now(MSK).date().isoformat()
        with self.db:
            self.db.execute('''INSERT INTO request_metrics VALUES (?,?,?)
                ON CONFLICT(day,name) DO UPDATE SET value=value+excluded.value''', (day,name,amount))

    def skip_owner(self, owner_id, reason, qid):
        with self.db:
            if owner_id:
                count = self.db.execute('UPDATE queue SET sent=-1 WHERE sent=0 AND owner_id=?', (owner_id,)).rowcount
            else:
                count = self.db.execute('UPDATE queue SET sent=-1 WHERE id=? AND sent=0', (qid,)).rowcount
        self.bump('skipped_'+reason, count)
        return count

    def frozen(self):
        row = self.db.execute("SELECT value FROM settings WHERE key='tracker_frozen'").fetchone()
        return bool(row and row[0])

    def set_frozen(self, value):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO settings VALUES ('tracker_frozen',?)", (int(value),))

    def running(self, now=None):
        return not self.frozen() and active(now)

    def tracker_source(self):
        row = self.db.execute("SELECT value FROM settings WHERE key='tracker_source'").fetchone()
        return 'nft' if row and row[0] == 1 else 'market'

    def set_tracker_source(self, source):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO settings VALUES ('tracker_source',?)", (int(source == 'nft'),))

    def mode(self):
        return 'Заморожен администратором' if self.frozen() else 'Работает круглосуточно'

    def record(self, cid, gifts, complete=True, checkpoint=None):
        ready = self.db.execute('SELECT ready FROM collections WHERE id=?', (cid,)).fetchone()[0]
        hidden = 0
        with self.db:
            for gift in gifts:
                cur = self.db.execute('INSERT OR IGNORE INTO seen VALUES (?,?)', (cid, gift['slug']))
                if cur.rowcount and ready:
                    priority = 2 if price_bucket(gift) == 'expensive' else 0
                    owner_id = gift.get('tg_owner_id')
                    sent = 0 if owner_id or os.getenv('APP_MODE') == 'admin_dm' else -1
                    hidden += not bool(owner_id)
                    self.db.execute('INSERT INTO queue(collection,slug,payload,priority,owner_id,sent) VALUES (?,?,?,?,?,?)',
                                    (cid, gift['slug'], json.dumps(gift),priority,owner_id,sent))
                elif ready and os.getenv('APP_MODE') == 'admin_dm':
                    previous = self.db.execute('SELECT id,payload,owner FROM queue WHERE collection=? AND slug=?',
                                               (cid,gift['slug'])).fetchone()
                    if previous:
                        old_gift = json.loads(previous[1])
                        owner_data = json.loads(previous[2]) if previous[2] else None
                        if (old_gift.get('amounts') != gift.get('amounts') and
                                isinstance(owner_data, dict) and public_owner({'owner':owner_data})):
                            self.db.execute('INSERT INTO price_alerts(slug,payload,owner) VALUES (?,?,?)',
                                            (gift['slug'], json.dumps({'old':old_gift,'new':gift},ensure_ascii=False), previous[2]))
                        self.db.execute('UPDATE queue SET payload=?,owner_id=? WHERE id=?',
                                        (json.dumps(gift,ensure_ascii=False),gift.get('tg_owner_id'),previous[0]))
            if complete:
                self.db.execute('UPDATE collections SET ready=1 WHERE id=?', (cid,))
            if checkpoint is not None:
                checkpoint(self.db)
        self.bump('skipped_owner_unknown', hidden)


def serialize(g):
    prices = []
    amounts = []
    for p in getattr(g, 'resell_amount', None) or []:
        if type(p).__name__ == 'StarsTonAmount':
            prices.append(f'{p.amount / 10**9:g} TON')
            amounts.append(('TON', p.amount / 10**9))
        else:
            prices.append(f'{p.amount} Stars')
            amounts.append(('STARS', p.amount))
    owner = getattr(g, 'owner_id', None)
    return {'slug': g.slug, 'unique_id':str(g.id), 'title': g.title, 'num': g.num, 'price': ' / '.join(prices) or 'не указана', 'amounts': amounts,
            'tg_owner_id': getattr(owner, 'user_id', None)}


def price_bucket(gift):
    amounts = dict(gift.get('amounts', []))
    currency = 'TON' if 'TON' in amounts else 'STARS'
    amount = amounts.get(currency)
    if amount is None:
        raise ValueError('Нет цены для распределения по темам')
    low = float(os.getenv(currency+'_CHEAP_MAX', '5' if currency == 'TON' else '1000'))
    high = float(os.getenv(currency+'_MEDIUM_MAX', '50' if currency == 'TON' else '10000'))
    return 'cheap' if amount < low else 'medium' if amount < high else 'expensive'


def public_owner(result):
    gift = result.get('gift', result)
    owner = gift.get('owner') if isinstance(gift, dict) else None
    if not isinstance(owner, dict):
        return None
    kind = owner.get('seeType') or owner.get('type')
    if kind not in ('public', 'user', 'channel') or owner.get('hidden'):
        return None
    if kind == 'public' and not (owner.get('telegramId') or owner.get('username')):
        return None
    return owner if (owner.get('name') or owner.get('username')) else None


def owner_label(owner):
    name = str(owner.get('name') or owner.get('username'))
    username = owner.get('username')
    if username:
        return f'{name} (@{str(username).lstrip("@")})'
    telegram_id = owner.get('telegramId')
    return f'{name} (ID {telegram_id})' if telegram_id else name


async def ensure_price_topics(store, http):
    for bucket, title in [('cheap', 'Дешёвые'), ('medium', 'Средние'), ('expensive', 'Дорогие')]:
        if store.db.execute('SELECT 1 FROM price_topics WHERE bucket=?', (bucket,)).fetchone():
            continue
        async with http.post('https://api.telegram.org/bot'+os.environ['BOT_TOKEN']+'/createForumTopic',
                             json={'chat_id': int(os.environ['CHAT_ID']), 'name': title}) as resp:
            data = await resp.json()
        if not data.get('ok'):
            raise RuntimeError('Не удалось создать ценовую тему: '+data.get('description', 'ошибка'))
        with store.db:
            store.db.execute('INSERT INTO price_topics VALUES (?,?)', (bucket, data['result']['message_thread_id']))
        await asyncio.sleep(2)


async def scan(user, store):
    from market_scan import MarketScanner
    await MarketScanner(user, store, serialize, active_window=lambda: store.running() and
                        store.tracker_source() == 'market').run()


async def sync_collections(user, store, http):
    store.bump('tg_catalog_requests')
    catalog = await user(functions.payments.GetStarGiftsRequest(hash=0))
    for gift in catalog.gifts:
        if not (getattr(gift, 'availability_resale', 0) or
                getattr(gift, 'upgrade_stars', None) is not None or
                getattr(gift, 'upgrade_variants', 0)):
            continue
        if store.db.execute('SELECT 1 FROM collections WHERE id=?', (gift.id,)).fetchone():
            continue
        if not store.running():
            return
        title = gift.title or str(gift.id)
        with store.db:
            store.db.execute('INSERT INTO collections(id,title,topic) VALUES (?,?,?)',
                             (gift.id, title, None))
        log.warning('Добавлена коллекция: %s', title)
        await asyncio.sleep(2)


async def source_loop(user, store, http, filters, *, background_market=True):
    while True:
        if store.running():
            try:
                if store.tracker_source() == 'nft':
                    from nft_scan import scan_random_nfts
                    if not store.db.execute('SELECT 1 FROM collections WHERE enabled=1 LIMIT 1').fetchone():
                        await sync_collections(user, store, http)
                    await scan_random_nfts(user, store, http, filters)
                elif background_market:
                    await scan(user, store)
            except errors.FloodWaitError as exc:
                log.warning('Обход: FloodWait %s секунд', exc.seconds)
                until = time.monotonic()+exc.seconds
                while time.monotonic() < until:
                    await asyncio.sleep(min(30, until-time.monotonic()))
            except Exception as exc:
                log.warning('Обход: %s', type(exc).__name__)
        await asyncio.sleep(60)


async def catalog_loop(user, store, http):
    while True:
        if store.running():
            try:
                await sync_collections(user, store, http)
            except Exception as exc:
                log.warning('Каталог: %s', type(exc).__name__)
        await asyncio.sleep(60)


def track_see_headers(store, headers):
    from decimal import Decimal, InvalidOperation
    cost = headers.get('X-Request-Cost')
    try:
        if cost is None:
            store.bump('see_cost_unknown')
        else:
            nano = int(Decimal(cost)*10**9)
            if nano < 0:
                raise ValueError('Invalid cost')
            store.bump('see_cost_nano', nano)
            if nano:
                store.bump('see_paid_requests')
    except (InvalidOperation, ValueError, OverflowError):
        store.bump('see_cost_unknown')
    free = headers.get('X-Free-Remaining')
    if free is not None and str(free).isdigit():
        with store.db:
            store.db.execute("INSERT OR REPLACE INTO settings VALUES ('see_free_remaining',?)", (int(free),))


async def deliver_price_alert(http, store):
    if os.getenv('APP_MODE') != 'admin_dm':
        return
    row = store.db.execute('SELECT id,slug,payload,owner FROM price_alerts WHERE sent=0 ORDER BY id LIMIT 1').fetchone()
    if not row:
        return
    alert_id, slug, payload, owner = row
    change = json.loads(payload)
    old_gift, new_gift = change['old'], change['new']
    text = (f"<b>Изменилась цена · {html.escape(new_gift['title'])} #{new_gift['num']}</b>\n"
            f"Было · <b>{html.escape(old_gift['price'])}</b>\n"
            f"Стало · <b>{html.escape(new_gift['price'])}</b>\n"
            f"Владелец · {html.escape(owner_label(json.loads(owner)))}\n"
            f"<a href=\"https://t.me/nft/{html.escape(slug, quote=True)}\">Открыть NFT</a>")
    params = {'chat_id': int(os.environ['ADMIN_IDS'].split(',')[0]), 'text': text,
              'parse_mode': 'HTML', 'reply_markup': {'inline_keyboard': [[
                  {'text': 'Открыть NFT', 'url': 'https://t.me/nft/'+slug}]]}}
    async with http.post('https://api.telegram.org/bot'+os.environ['BOT_TOKEN']+'/sendMessage',json=params) as resp:
        result = await resp.json()
    if result.get('ok'):
        with store.db:
            store.db.execute('UPDATE price_alerts SET sent=1 WHERE id=?',(alert_id,))


async def deliver(http, store, filters):
    row = store.db.execute('''SELECT q.id,q.slug,q.payload,q.owner,c.topic FROM queue q
        JOIN collections c ON c.id=q.collection WHERE q.sent=0 AND c.enabled=1 ORDER BY q.priority,q.id LIMIT 1''').fetchone()
    if not row or not store.running() or store.tracker_source() != 'market':
        return
    qid, slug, payload, owner, topic = row
    gift = json.loads(payload)
    topic = store.db.execute('SELECT topic FROM price_topics WHERE bucket=?', (price_bucket(gift),)).fetchone()[0]
    if owner is None:
        last = store.db.execute("SELECT value FROM settings WHERE key='see_next'").fetchone()
        if last and time.time() < last[0]:
            return
    dm_mode = os.getenv('APP_MODE') == 'admin_dm'
    if gift.get('tg_owner_id') is not None:
        allowed, reason = await filters.check(gift.get('tg_owner_id'))
        if not allowed:
            store.skip_owner(gift.get('tg_owner_id'), reason, qid)
            log.warning('Лот пропущен до see.tg: %s (%s)', slug, reason)
            return
    elif not dm_mode:
        store.skip_owner(None, 'owner_unknown', qid)
        return
    if not store.running() or store.tracker_source() != 'market':
        return
    if owner is None:
        # Persist before the request: errors and restarts also respect the cooldown.
        with store.db:
            store.db.execute("INSERT OR REPLACE INTO settings VALUES ('see_next',?)", (time.time()+60,))
        store.bump('see_requests')
        try:
            async with http.get('https://kartoshka.free/v1/gift/'+slug,
                                headers={'Authorization': 'Bearer '+os.environ['SEE_TOKEN']}) as resp:
                track_see_headers(store, resp.headers)
                if resp.status == 429:
                    store.bump('see_rate_limited')
                    delay = max(60, int(resp.headers.get('Retry-After', '60')))
                    with store.db:
                        store.db.execute("INSERT OR REPLACE INTO settings VALUES ('see_next',?)", (time.time()+delay,))
                    return
                if resp.status != 200:
                    store.bump('see_http_errors')
                    log.warning('see.tg HTTP %s; очередь сохранена', resp.status)
                    return
                data = await resp.json()
                if not data.get('ok'):
                    store.bump('see_api_errors')
                    log.warning('see.tg отказал; очередь сохранена')
                    return
                store.bump('see_success')
                known = public_owner(data['result'])
                if known is None:
                    with store.db:
                        store.db.execute('UPDATE queue SET owner=?,sent=-1 WHERE id=?', ('null', qid))
                    log.warning('Пропущен скрытый или неизвестный владелец: %s', slug)
                    store.bump('skipped_see_owner_unknown')
                    return
                expected_owner = gift.get('tg_owner_id')
                if expected_owner is not None and str(known.get('telegramId', '')) != str(expected_owner):
                    with store.db:
                        store.db.execute('UPDATE queue SET sent=-1 WHERE id=?', (qid,))
                    log.warning('Владелец see.tg не совпадает с проверенным владельцем: %s', slug)
                    store.bump('skipped_owner_changed')
                    return
                owner = json.dumps(known, ensure_ascii=False)
                with store.db:
                    store.db.execute('UPDATE queue SET owner=? WHERE id=?', (owner, qid))
        except (aiohttp.ClientError, OSError, asyncio.TimeoutError, json.JSONDecodeError):
            store.bump('see_transport_errors')
            log.warning('Ошибка запроса see.tg; очередь сохранена')
            return
    if not store.running() or store.tracker_source() != 'market':
        return
    gift = json.loads(payload)
    owner_data = json.loads(owner)
    if public_owner({'owner': owner_data}) is None:
        with store.db:
            store.db.execute('UPDATE queue SET sent=-1 WHERE id=?', (qid,))
        return
    from market_ui import add_lot, group_card, keyboard
    lid = add_lot(store, gift, owner_data, queue_id=qid)
    dm_mode = os.getenv('APP_MODE') == 'admin_dm'
    if dm_mode:
        text = (f"<b>{html.escape(gift['title'])} #{gift['num']}</b>\n"
                f"Цена · <b>{html.escape(gift['price'])}</b>\n"
                f"Владелец · {html.escape(owner_label(owner_data))}\n"
                f"<a href=\"https://t.me/nft/{html.escape(gift['slug'], quote=True)}\">Открыть NFT</a>")
        destination = int(os.environ['ADMIN_IDS'].split(',')[0])
        params = {'chat_id': destination, 'text': text, 'parse_mode': 'HTML',
                  'reply_markup': {'inline_keyboard': [[{'text': 'Открыть NFT',
                      'url': 'https://t.me/nft/'+gift['slug']}]]}}
    else:
        text = group_card(gift)
        params = {'chat_id': int(os.environ['CHAT_ID']), 'message_thread_id': topic,
                  'text': text, 'parse_mode': 'HTML', 'reply_markup': keyboard(lid)}
    async with http.post('https://api.telegram.org/bot'+os.environ['BOT_TOKEN']+'/sendMessage',
                         json=params) as resp:
        result = await resp.json()
        if not result.get('ok'):
            log.warning('Telegram отправка: %s', result.get('description'))
            await asyncio.sleep(min(60, result.get('parameters', {}).get('retry_after', 5)))
            return
    with store.db:
        store.db.execute('UPDATE queue SET sent=1 WHERE id=?', (qid,))
        store.db.execute('UPDATE lots SET message_id=? WHERE id=?', (result['result']['message_id'],lid))
    store.bump('listings_published')


async def main(check=False):
    user = TelegramClient(os.environ['USER_SESSION'], int(os.environ['USER_API_ID']), os.environ['USER_API_HASH'],
                          device_model=os.getenv('USER_DEVICE_MODEL', 'Desktop'),
                          system_version=os.getenv('USER_SYSTEM_VERSION', 'Linux'),
                          app_version=os.getenv('USER_APP_VERSION', '1.0'), flood_sleep_threshold=0)
    await user.connect()
    try:
        if not await user.is_user_authorized():
            raise RuntimeError('Сессия не авторизована')
        if check:
            me = await user.get_me()
            print('Сессия авторизована; тип:', 'бот' if me.bot else 'пользователь')
            return
        required = ['BOT_TOKEN', 'CHAT_ID', 'ADMIN_IDS', 'SEE_TOKEN']
        missing = [key for key in required if not os.getenv(key)]
        if missing:
            raise RuntimeError('Заполните .env: '+', '.join(missing))
        admins = {int(x) for x in os.environ['ADMIN_IDS'].split(',')}
        chat = int(os.environ['CHAT_ID'])
        store = Store()
        bot = TelegramClient(os.getenv('BOT_SESSION', 'publisher'), int(os.environ['API_ID']), os.environ['API_HASH'], catch_up=True)
        await bot.start(bot_token=os.environ['BOT_TOKEN'])
        from market_ui import register
        from subscriptions import Access
        app_mode = os.getenv('APP_MODE', 'legacy')
        miniapp_mode = app_mode == 'miniapp'
        access = Access(store, miniapp=miniapp_mode, credits=miniapp_mode)
        await access.register(bot)
        claim = await register(bot, store, access=access, group_mode=app_mode not in ('miniapp', 'admin_dm'))
        from admin_panel import register as register_admin
        await register_admin(bot, store, access)
        from owner_filters import OwnerFilters
        filters = OwnerFilters(user, active_window=store.running, store=store, scope=os.environ['USER_SESSION'],
                               enforce_profile=os.getenv('OWNER_FILTERS_ENABLED') != '0',
                               paid_messages_only=os.getenv('OWNER_FILTERS_ENABLED') == 'paid')

        @bot.on(events.NewMessage(pattern=r'^/(add|remove|list|status|freeze|unfreeze|mode|nftadd)(?:@\w+)?(?:\s+(.*))?$'))
        async def command(event):
            if event.sender_id not in admins or (event.chat_id != chat and not event.is_private):
                return
            cmd, arg = event.pattern_match.groups()
            if cmd in ('mode', 'nftadd'):
                if cmd == 'nftadd':
                    from nft_scan import configure
                    try:
                        added = configure(store, (arg or '').strip())
                    except ValueError as exc:
                        await event.reply(str(exc))
                    else:
                        await event.reply('Граница выборки сохранена.' if added else 'Эта граница уже задана.')
                    return
                source = (arg or '').strip().lower()
                if source not in ('nft', 'market'):
                    await event.reply('Выбор режима: /mode nft или /mode market.')
                    return
                store.set_tracker_source(source)
                await event.reply('Парсинг случайных NFT включён.' if source == 'nft' else 'Листинги маркета включены.')
                return
            if cmd in ('freeze', 'unfreeze'):
                store.set_frozen(cmd == 'freeze')
                await event.reply('Поиск заморожен. Новые запросы остановлены.' if cmd == 'freeze' else
                                  'Поиск разморожен. В Mini App он запускается только кнопкой «Найти», круглосуточно.' if miniapp_mode and store.tracker_source() == 'market' else
                                  'Трекер разморожен. Сбор доступен круглосуточно.')
                return
            if cmd == 'add':
                if not arg or not arg.split()[0].isdigit():
                    await event.reply('Формат: /add ID_КОЛЛЕКЦИИ Название')
                    return
                cid = int(arg.split()[0])
                title = arg.partition(' ')[2].strip() or str(cid)
                existing = store.db.execute('SELECT topic FROM collections WHERE id=?', (cid,)).fetchone()
                if existing:
                    with store.db:
                        store.db.execute('UPDATE collections SET enabled=1 WHERE id=?', (cid,))
                else:
                    with store.db:
                        store.db.execute('INSERT INTO collections(id,title,topic) VALUES (?,?,?)', (cid,title,None))
                await event.reply('Коллекция добавлена в поиск Mini App.' if miniapp_mode else 'Коллекция добавлена. Первый полный проход — исходное состояние, без публикаций.')
            elif cmd == 'remove':
                if not arg or not arg.isdigit():
                    await event.reply('/remove ID_КОЛЛЕКЦИИ')
                    return
                with store.db:
                    store.db.execute('UPDATE collections SET enabled=0 WHERE id=?', (int(arg),))
                await event.reply('Отслеживание отключено.')
            elif cmd == 'list':
                rows = store.db.execute('SELECT id,title,enabled FROM collections').fetchall()
                lines = [f'{i}: {t} — {"вкл" if e else "выкл"}' for i,t,e in rows]
                for start in range(0, max(1,len(lines)), 30):
                    await event.reply('\n'.join(lines[start:start+30]) or 'Коллекций пока нет.', parse_mode=None)
            else:
                if store.tracker_source() == 'nft':
                    count = store.db.execute('SELECT count(*) FROM collections WHERE enabled=1').fetchone()[0]
                    await event.reply(f'{store.mode()}. Режим: парсинг случайных NFT. Коллекций: {count}.')
                    return
                if miniapp_mode:
                    await event.reply(f'{store.mode()}. Режим: Mini App, поиск только по нажатию. Фоновый сбор и публикации в группе отключены. Поиск доступен круглосуточно.')
                    return
                count = store.db.execute('SELECT count(*) FROM queue WHERE sent=0').fetchone()[0]
                total, ready = store.db.execute('SELECT count(*),coalesce(sum(ready),0) FROM collections WHERE enabled=1').fetchone()
                await event.reply(f'{store.mode()}. Коллекций: {total}, исходный обход завершён: {ready}. Очередь: {count}. Режим: листинги маркета.')

        mini_server = None
        tasks = []
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=25)) as http:
                access_task = asyncio.create_task(access.run())
                tasks.append(access_task)
                if miniapp_mode:
                    from miniapp_server import MiniAppServer
                    mini_server = MiniAppServer(user, store, filters, access, claim)
                    await mini_server.start()
                    tasks.append(asyncio.create_task(source_loop(user, store, http, filters, background_market=False)))
                    log.warning('Mini App запущен')
                    while True:
                        await asyncio.sleep(30)
                source_task = asyncio.create_task(source_loop(user, store, http, filters))
                catalog_task = asyncio.create_task(catalog_loop(user, store, http))
                tasks.extend((source_task,catalog_task))
                while True:
                    if store.running() and store.tracker_source() == 'market':
                        try:
                            await ensure_price_topics(store, http)
                            await deliver(http, store, filters)
                            await deliver_price_alert(http, store)
                        except errors.FloodWaitError as exc:
                            log.warning('Telegram FloodWait: %s секунд', exc.seconds)
                        except Exception as exc:
                            # Do not log request URLs or tokens.
                            log.exception('Ошибка цикла: %s', type(exc).__name__)
                    await asyncio.sleep(2)
        finally:
            if mini_server is not None:
                await mini_server.close()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await bot.disconnect()
    finally:
        await user.disconnect()


if __name__ == '__main__':
    logging.basicConfig(level=logging.WARNING)
    parser = argparse.ArgumentParser()
    parser.add_argument('--check-session', action='store_true')
    asyncio.run(main(parser.parse_args().check_session))
