import asyncio
import base64
import binascii
import html
import json
import logging
import os
import secrets
import time
from datetime import datetime
from urllib.parse import quote
from zoneinfo import ZoneInfo

import aiohttp
from telethon import events, types, utils
from market_ui import api, bot_username
from theme import icon, heading, button, back_row

log = logging.getLogger('subscriptions')
WALLET = 'UQAHPXMJTaUgAxM8vLNDKWrmC9d5FCbD3-UURlCW8EFil7jE'
NANO = 10**9
PLANS = {'hour': (500_000_000, 3600, '1 час'), 'day': (NANO, 86400, '1 день'), 'forever': (5*NANO, 0, 'Навсегда')}
PACKS = {'pack10': (500_000_000,10,'10 листингов'), 'pack30': (NANO,30,'30 листингов'), 'pack100': (3*NANO,100,'100 листингов')}
MAX_LISTINGS=1000

def listing_title(count):
    mod=count%100
    word='листингов' if 11<=mod<=14 else 'листинг' if count%10==1 else 'листинга' if 2<=count%10<=4 else 'листингов'
    return f'{count} {word}'

def listing_quote(count):
    if type(count) is not int or not 1<=count<=MAX_LISTINGS:
        raise ValueError(f'Выбери от 1 до {MAX_LISTINGS} листингов')
    if count<=10:amount=count*50_000_000
    elif count<=30:amount=500_000_000+(count-10)*25_000_000
    elif count<=100:amount=1_000_000_000+((count-30)*2_000_000_000+69)//70
    else:amount=count*30_000_000
    # Round upwards to 0.001 TON so the displayed total can be paid exactly.
    return ((amount+999_999)//1_000_000)*1_000_000



def address_raw(value):
    value = value.strip()
    if ':' in value:
        wc, key = value.split(':', 1)
        if wc not in ('0', '-1') or len(key) != 64:
            raise ValueError('Invalid TON address')
        bytes.fromhex(key)
        return wc+':'+key.upper()
    data = base64.urlsafe_b64decode(value+'='*((-len(value))%4))
    if len(data) != 36 or binascii.crc_hqx(data[:34], 0).to_bytes(2,'big') != data[34:]:
        raise ValueError('Invalid TON address')
    if data[0] not in (0x11, 0x51):
        raise ValueError('Mainnet TON address required')
    return str(int.from_bytes(data[1:2],'big',signed=True))+':'+data[2:34].hex().upper()


def ton(n):
    return format(n/NANO, '.9f').rstrip('0').rstrip('.')


def comment_of(msg):
    content = (msg or {}).get('message_content') or {}
    decoded = content.get('decoded') or {}
    return decoded.get('comment') or decoded.get('text') or ''


class Access:
    def __init__(self, store, miniapp=False, credits=False):
        self.store = store
        self.db = store.db
        self.admins = {int(x) for x in os.environ['ADMIN_IDS'].split(',')}
        self.chat = int(os.environ['CHAT_ID'])
        self.username = ''
        self.miniapp = miniapp
        self.credits = credits
        self.locks = {}
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS customers(uid INTEGER PRIMARY KEY, referrer INTEGER, created REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS subscriptions(uid INTEGER PRIMARY KEY, until_at REAL, lifetime INTEGER DEFAULT 0,
          pending_seconds INTEGER DEFAULT 0, kicked INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS invoices(memo TEXT PRIMARY KEY, uid INTEGER NOT NULL, plan TEXT NOT NULL,
          amount INTEGER NOT NULL, created REAL NOT NULL, expires REAL NOT NULL, paid_tx TEXT UNIQUE,
          paid_at REAL, notified INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS used_payments(hash TEXT PRIMARY KEY, memo TEXT UNIQUE);
        CREATE TABLE IF NOT EXISTS earnings(invoice TEXT PRIMARY KEY, uid INTEGER NOT NULL, amount INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS access_links(link TEXT PRIMARY KEY, uid INTEGER NOT NULL, expires REAL NOT NULL, revoked INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS withdrawals(id INTEGER PRIMARY KEY, uid INTEGER NOT NULL, amount INTEGER NOT NULL,
          wallet TEXT NOT NULL, memo TEXT UNIQUE NOT NULL, status TEXT DEFAULT 'pending', tx TEXT, created REAL NOT NULL, notified INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS listing_credits(id TEXT PRIMARY KEY,uid INTEGER NOT NULL,delta INTEGER NOT NULL,
          kind TEXT NOT NULL,lot_id INTEGER UNIQUE,invoice TEXT UNIQUE,created REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS credit_grants(action_id TEXT PRIMARY KEY,admin_uid INTEGER,target_uid INTEGER,amount INTEGER,created REAL);
        CREATE INDEX IF NOT EXISTS credits_user ON listing_credits(uid);
        CREATE TABLE IF NOT EXISTS listing_holds(lot_id INTEGER PRIMARY KEY,uid INTEGER NOT NULL,created REAL NOT NULL);
        ''')
        columns={r[1] for r in self.db.execute('PRAGMA table_info(invoices)')}
        with self.db:
            if 'grant_units' not in columns:self.db.execute('ALTER TABLE invoices ADD COLUMN grant_units INTEGER NOT NULL DEFAULT 0')
            if 'billing_kind' not in columns:self.db.execute("ALTER TABLE invoices ADD COLUMN billing_kind TEXT NOT NULL DEFAULT 'legacy'")

    @property
    def products(self):
        return PACKS if self.credits else PLANS

    def listing_balance(self, uid):
        return self.db.execute('SELECT coalesce(sum(delta),0) FROM listing_credits WHERE uid=?',(uid,)).fetchone()[0]

    def grant_listings(self, admin_uid, uid, amount, action_id):
        if admin_uid not in self.admins:raise ValueError('Доступ только администратору')
        if type(uid) is not int or not 0<uid<2**63:raise ValueError('Укажи Telegram ID пользователя')
        if type(amount) is not int or not 1<=amount<=100000:raise ValueError('Количество: от 1 до 100000')
        if not isinstance(action_id,str) or not 8<=len(action_id)<=120:raise ValueError('Некорректный идентификатор операции')
        previous=self.db.execute('SELECT admin_uid,target_uid,amount FROM credit_grants WHERE action_id=?',(action_id,)).fetchone()
        if previous:
            if previous!=(admin_uid,uid,amount):raise ValueError('Операция уже использована с другими параметрами')
            return {'uid':uid,'amount':amount,'available':self.available(uid),'duplicate':True}
        now=time.time()
        with self.db:
            self.db.execute('INSERT INTO credit_grants VALUES (?,?,?,?,?)',(action_id,admin_uid,uid,amount,now))
            self.db.execute("INSERT INTO listing_credits VALUES (?,?,?,'admin_grant',NULL,NULL,?)",('grant:'+action_id,uid,amount,now))
        return {'uid':uid,'amount':amount,'available':self.available(uid),'duplicate':False}

    def held(self, uid):
        return self.db.execute('SELECT count(*) FROM listing_holds WHERE uid=?',(uid,)).fetchone()[0]

    def available(self, uid):
        return self.listing_balance(uid)-self.held(uid)

    def legacy_entitled(self, uid):
        row=self.db.execute('SELECT until_at,lifetime,pending_seconds FROM subscriptions WHERE uid=?',(uid,)).fetchone()
        return bool(row and (row[1] or (row[0] or 0)>time.time() or row[2]>0))

    def exempt(self, uid):
        return uid in self.admins or self.legacy_entitled(uid)

    def can_claim(self, uid, lid):
        return self.allowed(uid) or bool(self.db.execute('SELECT 1 FROM listing_holds WHERE uid=? AND lot_id=?',(uid,lid)).fetchone())

    def reserve_listing(self, uid, lid):
        if not self.credits or self.exempt(uid):return True
        with self.db:
            self.db.execute('''INSERT OR IGNORE INTO listing_holds(lot_id,uid,created)
                SELECT ?,?,? WHERE (SELECT coalesce(sum(delta),0) FROM listing_credits WHERE uid=?)
                 -(SELECT count(*) FROM listing_holds WHERE uid=?)>0''',(lid,uid,time.time(),uid,uid))
        return bool(self.db.execute('SELECT 1 FROM listing_holds WHERE lot_id=? AND uid=?',(lid,uid)).fetchone())

    def release_listing(self, uid, lid):
        with self.db:self.db.execute('DELETE FROM listing_holds WHERE uid=? AND lot_id=?',(uid,lid))

    def complete_listing(self, uid, lid):
        # Called inside the same transaction as lots.delivered and its cooldown.
        held=self.db.execute('SELECT 1 FROM listing_holds WHERE uid=? AND lot_id=?',(uid,lid)).fetchone()
        if not held:
            if not self.credits or self.exempt(uid):return
            raise RuntimeError('Missing reserved listing credit')
        self.db.execute('INSERT OR IGNORE INTO listing_credits VALUES (?,?,?,\'claim\',?,NULL,?)',
                        ('claim:'+str(lid),uid,-1,lid,time.time()))
        self.db.execute('DELETE FROM listing_holds WHERE uid=? AND lot_id=?',(uid,lid))

    def lock(self, uid):
        return self.locks.setdefault(uid, asyncio.Lock())

    def touch(self, uid, arg=''):
        ref = int(arg[4:]) if arg.startswith('ref_') and arg[4:].isdigit() else None
        if ref == uid or not self.db.execute('SELECT 1 FROM customers WHERE uid=?',(ref,)).fetchone():
            ref = None
        with self.db:
            self.db.execute('INSERT OR IGNORE INTO customers VALUES (?,?,?)',(uid,ref,time.time()))

    def allowed(self, uid):
        if uid in self.admins:
            return True
        return self.legacy_entitled(uid) or (self.credits and self.available(uid)>0)

    def balance(self, uid):
        earned = self.db.execute('SELECT coalesce(sum(amount),0) FROM earnings WHERE uid=?',(uid,)).fetchone()[0]
        spent = self.db.execute("SELECT coalesce(sum(amount),0) FROM withdrawals WHERE uid=? AND status IN ('pending','paid')",(uid,)).fetchone()[0]
        return earned-spent

    def request_withdrawal(self, uid, wallet):
        wallet=wallet.strip()
        address_raw(wallet)
        amount=self.balance(uid)
        if amount<2*NANO:
            raise ValueError('Минимум для вывода — 2 TON. Доступно: '+ton(amount)+' TON.')
        memo='WD-'+secrets.token_hex(12)
        with self.db:
            cur=self.db.execute('INSERT INTO withdrawals(uid,amount,wallet,memo,created) VALUES (?,?,?,?,?)',
                                (uid,amount,wallet,memo,time.time()))
        return cur.lastrowid, amount

    def new_invoice(self, uid, plan=None, count=None):
        if count is not None:
            if not self.credits:raise ValueError('Покупка листингов недоступна')
            amount=listing_quote(count);units=count;plan='custom_'+str(count)
        else:
            if plan not in self.products:raise ValueError('Выбери количество листингов')
            amount,units,_ = self.products[plan]
        now=time.time()
        kind='credits' if self.credits else 'legacy'
        previous=self.db.execute('SELECT memo FROM invoices WHERE uid=? AND plan=? AND amount=? AND billing_kind=? AND paid_tx IS NULL AND expires>? ORDER BY created DESC LIMIT 1',(uid,plan,amount,kind,now)).fetchone()
        if previous:return previous[0]
        memo='MAIN-'+secrets.token_hex(12)
        with self.db:self.db.execute('INSERT INTO invoices(memo,uid,plan,amount,created,expires,grant_units,billing_kind) VALUES (?,?,?,?,?,?,?,?)',(memo,uid,plan,amount,now,now+3600,units if self.credits else 0,kind))
        return memo

    def settle(self, tx, now=None):
        now = time.time() if now is None else now
        if tx.get('emulated') or tx.get('finality') != 'finalized' or tx.get('now',now)>now-30:
            return None
        description=tx.get('description') or {}
        if description.get('aborted') or description.get('compute_ph',{}).get('success') is not True:
            return None
        msg=tx.get('in_msg') or {}
        if not msg.get('source') or msg.get('bounced') or address_raw(msg.get('destination','')) != address_raw(WALLET):
            return None
        memo=comment_of(msg)
        row=self.db.execute('SELECT uid,plan,amount,created,expires,paid_tx,grant_units,billing_kind FROM invoices WHERE memo=?',(memo,)).fetchone()
        if not row or row[5] or int(msg.get('value') or 0)<row[2] or not row[3]-5<=tx['now']<=row[4]:
            return None
        uid,plan,amount,*_=row
        is_credit=row[7]=='credits'
        if is_credit and row[6]<=0:return None
        if not is_credit and plan not in PLANS:return None
        seconds=0 if is_credit else PLANS[plan][1]
        with self.db:
            inserted=self.db.execute('INSERT OR IGNORE INTO used_payments VALUES (?,?)',(tx['hash'],memo))
            if not inserted.rowcount:return None
            self.db.execute('UPDATE invoices SET paid_tx=?,paid_at=? WHERE memo=?',(tx['hash'],tx['now'],memo))
            if is_credit:
                self.db.execute('INSERT OR IGNORE INTO listing_credits VALUES (?,?,?,\'purchase\',NULL,?,?)',
                                ('invoice:'+memo,uid,row[6],memo,now))
            self.db.execute('INSERT OR IGNORE INTO subscriptions(uid) VALUES (?)',(uid,))
            sub=self.db.execute('SELECT until_at,lifetime FROM subscriptions WHERE uid=?',(uid,)).fetchone()
            if is_credit:
                pass
            elif seconds == 0:
                self.db.execute('UPDATE subscriptions SET lifetime=1,kicked=0 WHERE uid=?',(uid,))
            elif not sub[1]:
                if self.miniapp:
                    self.db.execute('UPDATE subscriptions SET until_at=max(coalesce(until_at,0),?)+?+pending_seconds,pending_seconds=0,kicked=0 WHERE uid=?',(now,seconds,uid))
                elif (sub[0] or 0)>now:
                    self.db.execute('UPDATE subscriptions SET until_at=until_at+?,kicked=0 WHERE uid=?',(seconds,uid))
                else:
                    self.db.execute('UPDATE subscriptions SET pending_seconds=pending_seconds+?,until_at=NULL,kicked=0 WHERE uid=?',(seconds,uid))
            ref=self.db.execute('SELECT referrer FROM customers WHERE uid=?',(uid,)).fetchone()
            if ref and ref[0] and ref[0]!=uid:
                self.db.execute('INSERT OR IGNORE INTO earnings VALUES (?,?,?)',(memo,ref[0],amount//10))
        return uid

    def activate(self, uid):
        now=time.time()
        with self.db:
            self.db.execute('UPDATE subscriptions SET until_at=max(coalesce(until_at,0),?)+pending_seconds,pending_seconds=0,kicked=0 WHERE uid=? AND pending_seconds>0 AND lifetime=0',(now,uid))

    async def link(self, uid):
        if not self.allowed(uid):return None
        existing=self.db.execute('SELECT link FROM access_links WHERE uid=? AND revoked=0 AND expires>? ORDER BY expires DESC LIMIT 1',(uid,time.time()+60)).fetchone()
        if existing:return existing[0]
        expiry=int(time.time()+86400)
        result=await api('createChatInviteLink',chat_id=self.chat,name=f'access-{uid}',creates_join_request=True,expire_date=expiry)
        if not result.get('ok'):raise RuntimeError('Cannot create invite link')
        link=result['result']['invite_link']
        with self.db:self.db.execute('INSERT INTO access_links VALUES (?,?,?,0)',(link,uid,expiry))
        return link

    async def revoke_links(self, uid):
        for link, in self.db.execute('SELECT link FROM access_links WHERE uid=? AND revoked=0',(uid,)).fetchall():
            result=await api('revokeChatInviteLink',chat_id=self.chat,invite_link=link)
            if result.get('ok'):
                with self.db:self.db.execute('UPDATE access_links SET revoked=1 WHERE link=?',(link,))

    async def grant_notice(self, uid):
        if self.credits:
            result=await self.page(uid,heading('Оплата подтверждена','✅')
                +f'Пакет зачислен.\n<b>На балансе · {self.listing_balance(uid)} листингов</b>\n\n'
                +'Одно успешное получение карточки — один листинг. Остаток не сгорает.',
                {'inline_keyboard':[[self.app_button()],back_row()]})
            return result.get('ok')
        if self.miniapp:
            result=await self.page(uid,heading('Доступ активирован','✅')+'Оплата подтверждена.\nПодписка доступна в Mini App и привязана к твоему Telegram.',
                                   {'inline_keyboard':[[self.app_button()],back_row()]})
            return result.get('ok')
        member=await api('getChatMember',chat_id=self.chat,user_id=uid)
        status=member.get('result',{}).get('status')
        if status in ('member','administrator','creator','restricted'):
            self.activate(uid)
        elif status=='kicked':
            result=await api('unbanChatMember',chat_id=self.chat,user_id=uid,only_if_banned=True)
            if not result.get('ok'):return False
        link=await self.link(uid)
        result=await api('sendMessage',chat_id=uid,parse_mode='HTML',text=(
            heading('Оплата подтверждена', '✅')
            + 'Твоя персональная ссылка готова. Заявку примет бот.\n'
            'Отсчёт начнётся после вступления. При продлении действующего доступа время добавляется сразу.'),
            reply_markup={'inline_keyboard':[[button('Вступить в группу',url=link,emoji='🔗')],back_row()]})
        return result.get('ok')

    async def page(self, uid, text, markup, event=None):
        if isinstance(event, events.CallbackQuery.Event):
            result=await api('editMessageText',chat_id=uid,message_id=event.message_id,
                             text=text,parse_mode='HTML',reply_markup=markup)
            if result.get('ok') or 'not modified' in result.get('description',''):
                return result
        return await api('sendMessage',chat_id=uid,text=text,parse_mode='HTML',reply_markup=markup)

    def menu(self):
        if self.credits:
            return {'inline_keyboard':[[button(f'{title} · {ton(amount)} TON',callback='buy:'+key)]
                for key,(amount,_,title) in PACKS.items()]+[back_row()]}
        return {'inline_keyboard':[
            [button('1 час · 0,5 TON',callback='buy:hour')],
            [button('1 день · 1 TON',callback='buy:day')],
            [button('Навсегда · 5 TON',callback='buy:forever')],
            back_row()]}

    def app_button(self):
        return {'text':'Открыть MAIN · GIFTS','web_app':{'url':os.environ['MINIAPP_URL']}}

    async def plans(self, uid, event=None):
        if self.credits:
            return await self.page(uid,heading('Пакеты листингов','🔒')
                +'<b>10 листингов</b> · 0,5 TON\n<b>30 листингов</b> · 1 TON\n<b>100 листингов</b> · 3 TON\n\n'
                +'Списывается только успешно отправленная в личку карточка с владельцем. Поиск и просмотр не расходуют баланс.\n\n'
                +'<i>Остаток без срока действия. Для поиска нужен положительный остаток; сам NFT покупается отдельно.</i>',self.menu(),event)
        return await self.page(uid,heading('Тарифы', '🔒')
            + '<b>1 час</b>     0,5 TON\n<b>1 день</b>    1 TON\n<b>Навсегда</b>    5 TON\n\n'
            + ('Поиск в Mini App и контакты владельцев в личке.\n\n' if self.miniapp else 'Персональный вход в закрытую группу и контакты владельцев.\n\n')
            + ('<i>Доступ активируется после оплаты. Продление добавляется к действующему сроку.</i>' if self.miniapp else '<i>Первый отсчёт — со вступления. Продление добавляется к действующему сроку.</i>'),self.menu(),event)

    async def home(self, event, arg=''):
        self.touch(event.sender_id,arg)
        if self.credits:
            markup={'inline_keyboard':[[self.app_button()],
                [button('Купить листинги',callback='access:plans'),button('Мой баланс',callback='access:mine')],
                [button('Рефералы',callback='access:ref',emoji='👥')]]}
            if event.sender_id in self.admins:markup['inline_keyboard'].append([button('Управление',callback='admin:overview',emoji='⚙️')])
            return await self.page(event.sender_id,heading('Листинги на твоих условиях','💎')
                +f'<b>На балансе · {self.available(event.sender_id)} листингов</b>\n\n'
                +'Найди подходящий лот в Mini App и забери карточку с контактом владельца.\n'
                +'Одно успешное получение — один листинг. Остаток не сгорает.\n\n'
                +'10 · 0,5 TON     30 · 1 TON     100 · 3 TON',markup,event)
        if self.miniapp:
            markup={'inline_keyboard':[[self.app_button()],
                [button('Тарифы',callback='access:plans'),button('Рефералы',callback='access:ref',emoji='👥')]]}
            if event.sender_id in self.admins:
                markup['inline_keyboard'].append([button('Управление',callback='admin:overview',emoji='⚙️')])
            return await self.page(event.sender_id,heading('Поиск подарков по запросу','💎')
                +'Открой Mini App и нажми «Найти 10 листингов».\nОдновременные запросы объединяются в общий поиск.\n\n'
                +'Забери подходящий лот — карточка с владельцем придёт сюда.\n\n'
                +'<i>Подписка и реферальный баланс привязаны к твоему Telegram.</i>',markup,event)
        markup={'inline_keyboard':[
            [button('Мой доступ',callback='access:mine',emoji='🔒'),button('Тарифы',callback='access:plans')],
            [button('Рефералы',callback='access:ref',emoji='👥')],
            [button('Как это работает',callback='access:help')]]}
        if event.sender_id in self.admins:
            markup['inline_keyboard'].append([button('Управление',callback='admin:overview',emoji='⚙️')])
        return await self.page(event.sender_id,heading('Закрытая лента подарков', '💎')
            + 'Новые листинги Telegram.\nКонтакты владельцев — в личных карточках.\n\n'
            + '<b>Три категории</b>\nДешёвые · Средние · Дорогие\n\n'
            + f"{icon('⏰')} Поиск · круглосуточно\n"
            + '<i>Занятие лотов доступно круглосуточно.</i>',markup,event)

    async def show_access(self, uid, event=None):
        if self.credits:
            text=f'<b>Доступно · {self.available(uid)} листингов</b>\nВсего на балансе · {self.listing_balance(uid)}\n'
            if self.held(uid):text+=f'Ожидает доставки · {self.held(uid)}\n'
            if self.exempt(uid):text+='\nДействует доступ без списания (администратор или прежняя оплаченная подписка).\n'
            return await self.page(uid,heading('Мой баланс','🔒')+text+'\nОстаток не сгорает. Поиск и просмотр не списывают листинги.',
                {'inline_keyboard':[[self.app_button()],[button('Пополнить баланс',callback='access:plans')],back_row()]},event)
        row=self.db.execute('SELECT until_at,lifetime,pending_seconds FROM subscriptions WHERE uid=?',(uid,)).fetchone()
        if not self.allowed(uid):
            await self.page(uid,heading('Мой доступ', '🔒')+'Подписка не активна.\nВыбери подходящий срок доступа.',
                {'inline_keyboard':[[button('Выбрать тариф',callback='access:plans')],back_row()]},event)
            return
        if uid in self.admins:text='<b>Администратор</b>\nДоступ без ограничений.'
        elif row[1]:text='<b>Навсегда</b>\nДоступ без ограничений по времени.'
        elif row[2]:text=f'<b>Оплачено · {row[2]//60} мин.</b>\nОтсчёт начнётся после вступления.'
        else:text='<b>Активен до</b>\n'+datetime.fromtimestamp(row[0],ZoneInfo('Europe/Moscow')).strftime('%d.%m.%Y · %H:%M МСК')
        if self.miniapp:
            return await self.page(uid,heading('Мой доступ','🔒')+text,{'inline_keyboard':[[self.app_button()],
                [button('Продлить доступ',callback='access:plans')],back_row()]},event)
        if uid in self.admins:
            return await self.page(uid,heading('Мой доступ','🔒')+text,
                {'inline_keyboard':[back_row()]},event)
        link=await self.link(uid)
        await self.page(uid,heading('Мой доступ', '🔒')+text,
            {'inline_keyboard':[[button('Вступить в группу',url=link,emoji='🔗')],
                                 [button('Продлить доступ',callback='access:plans')],back_row()]},event)

    async def referrals(self, uid, event=None):
        if not self.username:
            self.username = await bot_username()
        self.touch(uid)
        count=self.db.execute('SELECT count(*) FROM customers WHERE referrer=?',(uid,)).fetchone()[0]
        paid=self.db.execute('SELECT count(DISTINCT i.uid) FROM invoices i JOIN customers c ON c.uid=i.uid WHERE c.referrer=? AND i.paid_tx IS NOT NULL',(uid,)).fetchone()[0]
        await self.page(uid,heading('Реферальная программа', '👥')
            + f'Приглашено · <b>{count}</b>\nОплатили · <b>{paid}</b>\n\n'
            + f'<b>Доступно к выводу · {ton(self.balance(uid))} TON</b>\n\n'
            + f'{icon("🔗")} <b>Твоя ссылка</b>\nhttps://t.me/{self.username}?start=ref_{uid}\n\n'
            + 'Вознаграждение · 10% от каждой покупки пакета.\nМинимум вывода · 2 TON.\n'
            + '<i>Выплаты по заявке администратору.</i>',
            {'inline_keyboard':[[button('Вывести TON',callback='access:withdraw')],back_row()]},event)

    async def help(self,uid,event=None):
        if self.credits:
            return await self.page(uid,heading('Как это работает')
                +'<b>01 · Купи пакет</b>\n10, 30 или 100 листингов. Баланс хранится на твоём Telegram аккаунте без срока действия.\n\n'
                +'<b>02 · Найди подарок</b>\nПоложительный остаток открывает общий поиск. Сам поиск ничего не списывает.\n\n'
                +'<b>03 · Забери карточку</b>\nКонтакт владельца придёт в личку, и спишется один листинг. Ошибка доставки или занятый лот — без списания. Интервал — 30 секунд.\n\n'
                +'<i>Ты покупаешь карточки с контактами, не NFT. При неопределённом результате доставки листинг временно резервируется до повторной попытки.</i>',
                {'inline_keyboard':[[self.app_button()],back_row()]},event)
        if self.miniapp:
            return await self.page(uid,heading('Как это работает')
                +'<b>01 · Telegram</b>\nОткрой Mini App из бота. Подписка, рефералы и лоты привязаны к твоему аккаунту.\n\n'
                +'<b>02 · Общий поиск</b>\nНажми «Найти листинги». Одновременные нажатия подключаются к одной подборке до 10 лотов. Без нажатий фоновый поиск не работает.\n\n'
                +'<b>03 · Твой лот</b>\nНажми «Забрать лот». Контакт владельца придёт в личку. Один лот может забрать один человек; интервал — 30 секунд.\n\n'
                +'<i>Занятие закрепляет карточку, но не бронирует NFT на маркете.</i>',
                {'inline_keyboard':[[self.app_button()],back_row()]},event)
        await self.page(uid,heading('Как это работает')
            + '<b>01 · Доступ</b>\nВыбери тариф и оплати TON с комментарием из счёта. После подтверждения бот выдаст персональную ссылку.\n\n'
            + '<b>02 · Лента</b>\nОбъявления распределены по трём ценовым категориям. Поиск доступен круглосуточно.\n\n'
            + '<b>03 · Твой лот</b>\nНажми «Занять лот». Карточка с владельцем придёт в личку, а публикация в группе закроется. Интервал — 30 секунд.\n\n'
            + '<i>Занятие закрепляет карточку в трекере; оно не бронирует NFT на маркете.</i>',
            {'inline_keyboard':[[button('Выбрать тариф',callback='access:plans')],back_row()]},event)

    async def register(self, bot):
        self.username=await bot_username(bot)

        @bot.on(events.CallbackQuery(pattern=rb'^(buy|check|access):([a-zA-Z0-9_-]+)$'))
        async def clicked(event):
            if not event.is_private:return
            self.touch(event.sender_id)
            await event.answer()
            op,arg=event.data.decode().split(':',1)
            if op=='buy' and arg in self.products:
                row=self.db.execute('SELECT lifetime FROM subscriptions WHERE uid=?',(event.sender_id,)).fetchone()
                if not self.credits and row and row[0]:await self.show_access(event.sender_id);return
                memo=self.new_invoice(event.sender_id,arg)
                amount=self.products[arg][0]
                url=f'https://app.tonkeeper.com/transfer/{WALLET}?amount={amount}&text={quote(memo)}'
                await api('sendMessage',chat_id=event.sender_id,parse_mode='HTML',text=(
                    heading('Счёт на оплату')
                    + f'<b>{self.products[arg][2]} · {ton(amount)} TON</b>\n\n'
                    +
                    f'Кошелёк:\n<code>{WALLET}</code>\n\n'
                    f'Обязательный комментарий:\n<code>{memo}</code>\n\n'
                    'Отправь указанную сумму TON в основной сети с этим комментарием в течение часа. Комиссия оплачивается отдельно. '
                    'Не отправляй жетоны или NFT. Бот проверит перевод автоматически.\n'
                    'Без комментария платёж не активируется автоматически.'),reply_markup={'inline_keyboard':[
                        [button('Оплатить в Tonkeeper',url=url)],
                        [button('Проверить оплату',callback='check:'+memo)],
                        [button('К пакетам',callback='access:plans')]]})
            elif op=='buy':await self.plans(event.sender_id,event)
            elif op=='check':
                row=self.db.execute('SELECT paid_tx FROM invoices WHERE memo=? AND uid=?',(arg,event.sender_id)).fetchone()
                if row and row[0]:await self.show_access(event.sender_id)
                else:await self.page(event.sender_id,heading('Ожидаем оплату', '⏰')+'Подтверждённый перевод пока не найден.\nПроверка — каждые 30 секунд. После подтверждения бот пришлёт персональную ссылку.',{'inline_keyboard':[[button('Проверить ещё раз',callback='check:'+arg)],back_row()]},event)
            elif op=='access' and arg=='ref':await self.referrals(event.sender_id,event)
            elif op=='access' and arg=='home':await self.home(event)
            elif op=='access' and arg=='plans':await self.plans(event.sender_id,event)
            elif op=='access' and arg=='help':await self.help(event.sender_id,event)
            elif op=='access' and arg=='withdraw':
                await self.page(event.sender_id,heading('Вывод средств')+f'<b>Доступно · {ton(self.balance(event.sender_id))} TON</b>\nМинимум · 2 TON\n\nОтправь команду с адресом кошелька:\n<code>/withdraw TON_КОШЕЛЁК</code>\n\n<i>Выплату выполняет администратор.</i>',{'inline_keyboard':[[button('К рефералам',callback='access:ref')],back_row()]},event)
            elif op=='access':await self.show_access(event.sender_id,event)

        @bot.on(events.NewMessage(pattern=r'^/(subscribe|ref|access|withdraw)(?:@\w+)?(?:\s+(.*))?$'))
        async def command(event):
            if not event.is_private:return
            cmd,arg=event.pattern_match.groups()
            self.touch(event.sender_id)
            if cmd=='ref':await self.referrals(event.sender_id)
            elif cmd=='access':await self.show_access(event.sender_id)
            elif cmd=='subscribe':await self.plans(event.sender_id)
            else:
                try:
                    wid,amount=self.request_withdrawal(event.sender_id,arg or '')
                    await event.reply(f'Заявка №{wid} на {ton(amount)} TON создана. Сумма зарезервирована. Выплату выполнит администратор.')
                except (ValueError,binascii.Error):await event.reply('Формат: /withdraw TON_КОШЕЛЁК. Укажи корректный адрес основной сети TON.')

        @bot.on(events.Raw(types=types.UpdateBotChatInviteRequester))
        async def join(update):
            if self.miniapp:return
            if utils.get_peer_id(update.peer)!=self.chat:return
            uid=update.user_id
            async with self.lock(uid):
                invite=getattr(update.invite,'link',None)
                valid=self.db.execute('SELECT 1 FROM access_links WHERE link=? AND uid=? AND revoked=0 AND expires>?',(invite,uid,time.time())).fetchone()
                if not valid or not self.allowed(uid):
                    await api('declineChatJoinRequest',chat_id=self.chat,user_id=uid);return
                result=await api('approveChatJoinRequest',chat_id=self.chat,user_id=uid)
                if result.get('ok'):
                    self.activate(uid)
                    await self.revoke_links(uid)
                    await self.show_access(uid)

        @bot.on(events.ChatAction(chats=self.chat))
        async def member_joined(event):
            if self.miniapp:return
            if not (event.user_joined or event.user_added):return
            for uid in event.user_ids or []:
                async with self.lock(uid):
                    if self.allowed(uid):
                        self.activate(uid)
                        continue
                    member=await api('getChatMember',chat_id=self.chat,user_id=uid)
                    if not member.get('ok') or member['result']['status'] in ('administrator','creator'):continue
                    banned=await api('banChatMember',chat_id=self.chat,user_id=uid,revoke_messages=False)
                    if banned.get('ok'):
                        await api('unbanChatMember',chat_id=self.chat,user_id=uid,only_if_banned=True)

        @bot.on(events.NewMessage(pattern=r'^/reject_withdraw\s+(\d+)$'))
        async def reject(event):
            if not event.is_private or event.sender_id not in self.admins:return
            wid=int(event.pattern_match.group(1))
            with self.db:
                row=self.db.execute("SELECT uid FROM withdrawals WHERE id=? AND status='pending' AND tx IS NULL",(wid,)).fetchone()
                self.db.execute("UPDATE withdrawals SET status='rejected' WHERE id=? AND status='pending' AND tx IS NULL",(wid,))
            await event.reply('Заявка отклонена, резерв возвращён.' if row else 'Ожидающая заявка не найдена.')
            if row:await api('sendMessage',chat_id=row[0],text=f'Заявка №{wid} отклонена. Средства возвращены на реферальный баланс.')

    async def scan_chain(self, http):
        pending=self.db.execute('SELECT min(created) FROM invoices WHERE paid_tx IS NULL').fetchone()[0]
        withdrawal=self.db.execute("SELECT min(created) FROM withdrawals WHERE status='pending'").fetchone()[0]
        starts=[x for x in (pending,withdrawal) if x is not None]
        if not starts:return
        start=int(min(starts))-5
        # Time-window pagination avoids losing transfers during a restart or busy wallet.
        offset=0
        while True:
            headers={'X-API-Key':os.environ['TONCENTER_API_KEY']} if os.getenv('TONCENTER_API_KEY') else {}
            async with http.get('https://toncenter.com/api/v3/transactions',params={'account':WALLET,'start_utime':start,'limit':100,'offset':offset,'sort':'asc'},headers=headers) as resp:
                if resp.status!=200:raise RuntimeError('TON indexer HTTP '+str(resp.status))
                data=await resp.json()
            transactions=data.get('transactions')
            if not isinstance(transactions,list):raise RuntimeError('Invalid TON indexer response')
            for tx in transactions:
                msg=tx.get('in_msg') or {};memo=comment_of(msg)
                invoice=self.db.execute('SELECT uid FROM invoices WHERE memo=?',(memo,)).fetchone()
                if invoice:
                    async with self.lock(invoice[0]):self.settle(tx)
                self.match_withdrawal(tx)
            if len(transactions)<100:break
            offset+=100
            await asyncio.sleep(1)

    def match_withdrawal(self,tx):
        if tx.get('emulated') or tx.get('finality')!='finalized' or tx.get('now',time.time())>time.time()-30 or tx.get('description',{}).get('aborted'):
            return
        for msg in tx.get('out_msgs') or []:
            memo=comment_of(msg)
            row=self.db.execute("SELECT id,amount,wallet FROM withdrawals WHERE memo=? AND status='pending'",(memo,)).fetchone()
            if not row:continue
            if address_raw(msg.get('source',''))!=address_raw(WALLET) or address_raw(msg.get('destination',''))!=address_raw(row[2]) or int(msg.get('value') or 0)<row[1] or msg.get('bounced'):
                continue
            # The receiving transaction must also be successful, checked by the loop below.
            # Do not mark sent transfers as paid before recipient execution is confirmed.
            with self.db:
                self.db.execute("UPDATE withdrawals SET tx=? WHERE id=? AND status='pending'",(tx['hash'],row[0]))

    async def expire(self):
        rows=self.db.execute('SELECT uid FROM subscriptions WHERE lifetime=0 AND pending_seconds=0 AND until_at<=? AND kicked=0',(time.time(),)).fetchall()
        for uid, in rows:
            if uid in self.admins:continue
            async with self.lock(uid):
                if self.allowed(uid):continue
                if self.miniapp:
                    with self.db:self.db.execute('UPDATE subscriptions SET kicked=1 WHERE uid=?',(uid,))
                    await self.page(uid,heading('Доступ завершён','⏰')+'Срок подписки закончился. Выбери новый тариф, чтобы снова искать и забирать лоты.',self.menu())
                    continue
                member=await api('getChatMember',chat_id=self.chat,user_id=uid)
                status=member.get('result',{}).get('status')
                if not member.get('ok') or status in ('creator','administrator'):continue
                if status not in ('left','kicked'):
                    result=await api('banChatMember',chat_id=self.chat,user_id=uid,revoke_messages=False)
                    if not result.get('ok'):continue
                unban=await api('unbanChatMember',chat_id=self.chat,user_id=uid,only_if_banned=True)
                if not unban.get('ok'):continue
                await self.revoke_links(uid)
                with self.db:self.db.execute('UPDATE subscriptions SET kicked=1 WHERE uid=?',(uid,))
                await self.page(uid,heading('Доступ завершён', '⏰')+'Время подписки закончилось.\nВыбери новый срок, чтобы вернуться в ленту.',self.menu())

    async def run(self):
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=25)) as http:
            while True:
                try:
                    await self.scan_chain(http)
                    await self.confirm_withdrawals(http)
                except Exception as exc:log.warning('Блокчейн: %s',type(exc).__name__)
                try:
                    for uid, in self.db.execute('SELECT DISTINCT uid FROM invoices WHERE paid_tx IS NOT NULL AND notified=0').fetchall():
                        async with self.lock(uid):
                            if await self.grant_notice(uid):
                                with self.db:self.db.execute('UPDATE invoices SET notified=1 WHERE uid=? AND paid_tx IS NOT NULL',(uid,))
                    await self.withdrawal_notifications()
                except Exception as exc:log.warning('Подписки: %s',type(exc).__name__)
                try:
                    await self.expire()
                except Exception as exc:log.warning('Истечение доступа: %s',type(exc).__name__)
                await asyncio.sleep(30)

    async def confirm_withdrawals(self,http):
        rows=self.db.execute("SELECT id,uid,amount,wallet,memo,created FROM withdrawals WHERE status='pending' AND tx IS NOT NULL").fetchall()
        for wid,uid,amount,wallet,memo,created in rows:
            offset=0
            confirmed=False
            while True:
                headers={'X-API-Key':os.environ['TONCENTER_API_KEY']} if os.getenv('TONCENTER_API_KEY') else {}
                async with http.get('https://toncenter.com/api/v3/transactions',params={'account':wallet,'start_utime':int(created)-5,'limit':100,'offset':offset,'sort':'asc'},headers=headers) as resp:
                    if resp.status!=200:raise RuntimeError('Withdrawal indexer unavailable')
                    txs=(await resp.json()).get('transactions',[])
                for tx in txs:
                    msg=tx.get('in_msg') or {}
                    if comment_of(msg)!=memo or tx.get('finality')!='finalized' or tx.get('emulated') or tx.get('now',time.time())>time.time()-30:continue
                    if tx.get('description',{}).get('aborted') or tx.get('description',{}).get('compute_ph',{}).get('success') is not True:continue
                    if msg.get('bounced') or address_raw(msg.get('source',''))!=address_raw(WALLET) or address_raw(msg.get('destination',''))!=address_raw(wallet) or int(msg.get('value') or 0)<amount:continue
                    confirmed=True
                    break
                if confirmed or len(txs)<100:break
                offset+=100
                await asyncio.sleep(1)
            if confirmed:
                with self.db:self.db.execute("UPDATE withdrawals SET status='paid' WHERE id=? AND status='pending'",(wid,))
                await self.page(uid,heading('Вывод выполнен', '✅')+f'<b>{ton(amount)} TON</b>\nЗаявка №{wid}\n\nПолучение подтверждено в блокчейне.',{'inline_keyboard':[[button('Реферальный баланс',callback='access:ref')],back_row()]})

    async def withdrawal_notifications(self):
        rows=self.db.execute("SELECT id,uid,amount,wallet,memo FROM withdrawals WHERE status='pending' AND notified=0").fetchall()
        for wid,uid,amount,wallet,memo in rows:
            success=True
            for admin in self.admins:
                d=await api('sendMessage',chat_id=admin,parse_mode='HTML',text=(
                    heading(f'Заявка на вывод №{wid}')
                    + f'Пользователь · {uid}\nСумма · <b>{ton(amount)} TON</b>\n'
                    f'Кошелёк: <code>{html.escape(wallet)}</code>\nКомментарий: <code>{memo}</code>\n\n'
                    'Отправь перевод вручную. Бот проверит его в блокчейне.\n'
                    f'Отклонить: /reject_withdraw {wid}'))
                success=success and bool(d.get('ok'))
            if success:
                with self.db:self.db.execute('UPDATE withdrawals SET notified=1 WHERE id=?',(wid,))
