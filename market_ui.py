import asyncio
import html
import json
import os
import re
from pathlib import Path

import aiohttp
from telethon import events

from theme import ICONS, icon, heading, button


async def api(method, **params):
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=25)) as http:
        async with http.post('https://api.telegram.org/bot'+os.environ['BOT_TOKEN']+'/'+method, json=params) as resp:
            return await resp.json()


async def bot_username(bot=None):
    username = (await bot.get_me()).username if bot is not None else None
    if not isinstance(username, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{4,31}', username):
        result = await api('getMe')
        username = result.get('result', {}).get('username') if result.get('ok') else None
    if not isinstance(username, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{4,31}', username):
        raise RuntimeError('Не удалось получить username бота')
    return username


def setup(store):
    store.db.executescript('''
    CREATE TABLE IF NOT EXISTS lots(id INTEGER PRIMARY KEY, queue_id INTEGER UNIQUE,
      payload TEXT NOT NULL, owner TEXT NOT NULL, message_id INTEGER,
      claimed_by INTEGER, delivered INTEGER DEFAULT 0);
    ''')


def group_card(gift, test=False, taken=False):
    if taken:
        return f"{icon('✅')} <b>Лот занят</b>"
    return (heading('Листинг', '💎')
            + f"<b>{html.escape(gift['title'])} #{gift['num']}</b>\n"
            + f"Цена · <b>{html.escape(gift['price'])}</b>\n\n"
            + f'{icon("🔗")} <a href="https://t.me/nft/{html.escape(gift["slug"], quote=True)}">Открыть NFT</a>\n'
            + ('\n<i>Проверочный листинг</i>' if test else '')
            + '\n<i>Контакт владельца — после занятия лота.</i>')


def keyboard(lid, taken=False):
    return {'inline_keyboard': [[button('Лот занят' if taken else 'Занять лот',
                                       callback=f'claim:{lid}', emoji='✅' if taken else '🔒')]]}


def add_lot(store, gift, owner, queue_id=None, message_id=None):
    with store.db:
        if queue_id is not None:
            existing = store.db.execute('SELECT id FROM lots WHERE queue_id=?',(queue_id,)).fetchone()
            if existing: return existing[0]
        cur = store.db.execute('INSERT INTO lots(queue_id,payload,owner,message_id) VALUES (?,?,?,?)',
                               (queue_id,json.dumps(gift),json.dumps(owner),message_id))
    return cur.lastrowid


async def update_group(store, lid):
    row=store.db.execute('SELECT payload,message_id FROM lots WHERE id=?',(lid,)).fetchone()
    if not row or not row[1]:return
    result=await api('editMessageText',chat_id=int(os.environ['CHAT_ID']),message_id=row[1],
                    text=group_card(json.loads(row[0]),taken=True),parse_mode='HTML',reply_markup={'inline_keyboard':[]})
    return result.get('ok')


async def register(bot, store, access=None, group_mode=True):
    from main import owner_label
    setup(store)
    username=await bot_username(bot)
    locks={}
    user_locks={}

    async def claim(lid, uid):
        async with user_locks.setdefault(uid, asyncio.Lock()), locks.setdefault(lid, asyncio.Lock()):
            row=store.db.execute('SELECT payload,owner,claimed_by,delivered FROM lots WHERE id=?',(lid,)).fetchone()
            if not row:return 'Лот не найден.',None
            if row[2] is not None and row[2]!=uid:return 'Этот лот уже занят.',None
            if row[3]:
                if group_mode:
                    await update_group(store,lid)
                return 'Карточка уже отправлена тебе в личку.',None
            if access is not None and not access.can_claim(uid,lid):
                return 'Листинги на балансе закончились. Пополни пакет в Mini App.',f'https://t.me/{username}?start=subscribe'
            if group_mode:
                member=await api('getChatMember',chat_id=int(os.environ['CHAT_ID']),user_id=uid)
                if not member.get('ok') or member['result']['status'] in ('left','kicked'):
                    return 'Занять лот могут только участники группы.',None
            if access is not None and not access.reserve_listing(uid,lid):
                return 'Листинги на балансе закончились. Пополни пакет в Mini App.',f'https://t.me/{username}?start=subscribe'
            with store.db:
                cur=store.db.execute('UPDATE lots SET claimed_by=? WHERE id=? AND (claimed_by IS NULL OR claimed_by=?)',(uid,lid,uid))
            if not cur.rowcount:return 'Этот лот уже занят.',None
            gift,owner=json.loads(row[0]),json.loads(row[1])
            text=(heading('Твой лот', '💎')
                  + f"<b>{html.escape(gift['title'])} #{gift['num']}</b>\n"
                  + f"Цена · <b>{html.escape(gift['price'])}</b>\n\n"
                  + f'{icon("🔗")} <a href="https://t.me/nft/{html.escape(gift["slug"], quote=True)}">Открыть NFT</a>\n\n'
                  + f"{icon('👤')} <b>Владелец</b>\n{html.escape(owner_label(owner))}\n\n"
                  + '<i>Лот закреплён в трекере. Продажа на маркете остаётся открытой.</i>')
            buttons=[[button('Открыть NFT',url='https://t.me/nft/'+gift['slug'],emoji='🔗')]]
            if owner.get('username'):
                buttons.append([button('Написать владельцу',url='https://t.me/'+owner['username'].lstrip('@'),emoji='💬')])
            elif owner.get('telegramId'):
                buttons.append([button('Открыть владельца',url='tg://user?id='+str(owner['telegramId']),emoji='👤')])
            try:
                result=await api('sendMessage',chat_id=uid,text=text,parse_mode='HTML',reply_markup={'inline_keyboard':buttons})
            except Exception:
                return 'Доставка не подтверждена. Списания нет, листинг в резерве. Повтори получение в «Мои лоты».',f'https://t.me/{username}?start=claim_{lid}'
            if not result.get('ok'):
                if access is not None:
                    access.release_listing(uid,lid)
                with store.db:store.db.execute('UPDATE lots SET claimed_by=NULL WHERE id=? AND delivered=0',(lid,))
                if result.get('error_code')==403:
                    return 'Открой бота и нажми Start, чтобы получить лот.',f'https://t.me/{username}?start=claim_{lid}'
                return 'Доставка не удалась. Листинг не списан, попробуй позже.',None
            with store.db:
                if access is not None:
                    access.complete_listing(uid,lid)
                store.db.execute('UPDATE lots SET delivered=1 WHERE id=?',(lid,))
            if group_mode:
                await update_group(store,lid)
            return 'Лот занят. Карточка с владельцем отправлена в личку.',None

    @bot.on(events.CallbackQuery(pattern=rb'^claim:(\d+)$'))
    async def clicked(event):
        if not group_mode:
            await event.answer('Поиск и занятие лотов перенесены в Mini App. Открой бота.',alert=True)
            return
        if event.chat_id!=int(os.environ['CHAT_ID']):
            await event.answer('Кнопка работает в группе трекера.',alert=True);return
        try:
            text,url=await claim(int(event.pattern_match.group(1)),event.sender_id)
            await api('answerCallbackQuery',callback_query_id=str(event.query.query_id),text=text,show_alert=not bool(url),**({'url':url} if url else {}))
        except Exception:
            await event.answer('Не удалось обработать лот. Повтори нажатие.',alert=True)

    @bot.on(events.NewMessage(pattern=r'^/start(?:@\w+)?(?:\s+(.*))?$'))
    async def start(event):
        if not event.is_private:return
        arg=event.pattern_match.group(1) or ''
        if access is not None:
            access.touch(event.sender_id,arg)
        if arg.startswith('claim_') and arg[6:].isdigit():
            if access is not None and not access.can_claim(event.sender_id,int(arg[6:])):
                await access.home(event,arg)
                return
            text,_=await claim(int(arg[6:]),event.sender_id)
            await bot.send_message(event.chat_id,text,parse_mode=None)
            return
        if access is not None:
            await access.home(event,arg)
            return
        await api('sendMessage',chat_id=event.sender_id,parse_mode='HTML',
                  text=heading('Закрытая лента подарков', '💎')
                  + 'Новые листинги Telegram. Контакты владельцев — в личных карточках.\n\n'
                  + 'Дешёвые · Средние · Дорогие\n'
                  + f"{icon('⏰')} Сбор · 12:00–00:00 МСК", reply_markup={'inline_keyboard':[]})
    return claim
