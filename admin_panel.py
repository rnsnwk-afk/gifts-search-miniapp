import html
import time
from datetime import datetime
from zoneinfo import ZoneInfo
from telethon import events
from market_ui import api
from theme import heading, button, back_row
from subscriptions import ton, PLANS, PACKS, listing_title


def allowed(event, admins):
    return event.is_private and event.sender_id in admins


def render(store, section):
    db=store.db
    if section=='requests':
        day=datetime.now(ZoneInfo('Europe/Moscow')).date().isoformat()
        today=dict(db.execute('SELECT name,value FROM request_metrics WHERE day=?',(day,)).fetchall())
        total=dict(db.execute('SELECT name,sum(value) FROM request_metrics GROUP BY name').fetchall())
        reasons=[('owner_unknown','Скрыт в Telegram'),('paid_messages','Платные сообщения'),
                 ('rating_above_2','Рейтинг выше 2'),('more_than_seven_nfts','Больше 7 NFT'),
                 ('profile_unavailable','Профиль недоступен'),('incomplete_inventory','Не удалось проверить все NFT'),
                 ('see_owner_unknown','Владелец скрыт'),('owner_changed','Владелец не совпал')]
        def block(values):
            def n(key):return values.get(key,0)
            before=sum(n('skipped_'+key) for key,_ in reasons[:6])
            errors=n('see_rate_limited')+n('see_http_errors')+n('see_api_errors')+n('see_transport_errors')
            return (f"Источник данных · <b>{n('see_requests')}</b> запросов\n"
                    f"Успешных ответов · {n('see_success')}\nОшибок / лимитов · {errors}\n"
                    f"Опубликовано · <b>{n('listings_published')}</b>\nОтсечено до Источник данных · <b>{before}</b>\n"
                    f"Проверок владельцев · {n('owner_checks')}\nПопаданий в кеш · {n('owner_cache_hits')}\n"
                    f"Telegram: каталог · {n('tg_catalog_requests')}, страницы маркета · {n('tg_market_requests')}\n"
                    f"Telegram: профили · {n('tg_profile_requests')}, страницы NFT · {n('tg_inventory_requests')}\n"
                    f"Быстрых проходов · {n('market_fast_scans')}, ранних остановок · {n('market_fast_stops')}\n"
                    f"Страниц сверки · {n('market_full_pages')}, исходного обхода · {n('market_baseline_pages')}\n"
                    f"Повторно использовано страниц без запроса · {n('market_page_reused')}")
        def demand(values):
            return (f"\nПоисков по нажатию · {values.get('search_started',0)}\n"
                    f"Присоединений к общему поиску · {values.get('search_shared',0)}\n"
                    f"Выдано готовых подборок без поиска · {values.get('search_cached',0)}\n"
                    f"Найдено лотов для Mini App · {values.get('listings_found',0)}")
        free=db.execute("SELECT value FROM settings WHERE key='see_free_remaining'").fetchone()
        costs=f"Известные списания Источник данных · {ton(total.get('see_cost_nano',0))} TON"
        if total.get('see_cost_unknown',0):
            costs+='\nНет данных о стоимости для '+str(total['see_cost_unknown'])+' ответов.'
        if free:costs+='\nБесплатных осталось по последнему ответу · '+str(int(free[0]))
        return (heading('Расход запросов', '📊')+f'<b>Сегодня · {day} · МСК</b>\n'+block(today)+demand(today)
                +'\n\n<b>Всего с начала учёта</b>\n'+block(total)+demand(total)
                +'\n\n<b>Причины пропуска · всего</b>\n'
                +'\n'.join(f'{label} · {total.get("skipped_"+key,0)}' for key,label in reasons)
                +'\n\n'+costs+'\n\n<i>Статистика читается из базы, без запросов к источнику данных. Прошлые расходы не восстановлены.</i>')
    if section=='users':
        rows=db.execute('SELECT c.uid,c.referrer,s.until_at,s.lifetime,s.pending_seconds FROM customers c LEFT JOIN subscriptions s ON s.uid=c.uid ORDER BY c.created DESC LIMIT 20').fetchall()
        lines=[]
        for uid,ref,until,lifetime,pending in rows:
            status='навсегда' if lifetime else 'ожидает вступления' if pending else 'до '+datetime.fromtimestamp(until,ZoneInfo('Europe/Moscow')).strftime('%d.%m %H:%M') if until and until>time.time() else 'без доступа'
            units=db.execute('SELECT coalesce(sum(delta),0) FROM listing_credits WHERE uid=?',(uid,)).fetchone()[0]
            held=db.execute('SELECT count(*) FROM listing_holds WHERE uid=?',(uid,)).fetchone()[0]
            if units or held:status=f'{units-held} листингов'+(f' · резерв {held}' if held else '')
            lines.append(f'<code>{uid}</code> · {status}'+(f' · реферер {ref}' if ref else ''))
        return heading('Пользователи', '👥')+('\n'.join(lines) or 'Пользователей пока нет.')
    if section=='payments':
        rows=db.execute('SELECT uid,plan,amount,paid_at,grant_units FROM invoices WHERE paid_tx IS NOT NULL ORDER BY paid_at DESC LIMIT 20').fetchall()
        return heading('Оплаты')+('\n'.join(f'<code>{uid}</code> · {html.escape((PACKS|PLANS).get(plan,(0,0,listing_title(units) if units else plan))[2])} · {ton(amount)} TON' for uid,plan,amount,_,units in rows) or 'Оплат пока нет.')
    if section=='withdrawals':
        rows=db.execute("SELECT id,uid,amount,wallet,memo,tx FROM withdrawals WHERE status='pending' ORDER BY created LIMIT 8").fetchall()
        return heading('Заявки на вывод')+('\n\n'.join(f'<b>№{wid}</b> · пользователь <code>{uid}</code>\n{ton(amount)} TON\n<code>{html.escape(wallet)}</code>\nКомментарий: <code>{memo}</code>\n'+('Перевод найден, ожидается подтверждение получения.' if tx else f'Переведи вручную либо отклони: /reject_withdraw {wid}') for wid,uid,amount,wallet,memo,tx in rows) or 'Ожидающих заявок нет.')
    customers=db.execute('SELECT count(*) FROM customers').fetchone()[0]
    active=db.execute('SELECT count(*) FROM subscriptions WHERE lifetime=1 OR until_at>? OR pending_seconds>0',(time.time(),)).fetchone()[0]
    count,revenue=db.execute('SELECT count(*),coalesce(sum(amount),0) FROM invoices WHERE paid_tx IS NOT NULL').fetchone()
    pending=db.execute("SELECT count(*) FROM withdrawals WHERE status='pending'").fetchone()[0]
    queued=db.execute('SELECT count(*) FROM queue WHERE sent=0').fetchone()[0]
    collections=db.execute('SELECT count(*) FROM collections WHERE enabled=1').fetchone()[0]
    sold=db.execute("SELECT coalesce(sum(delta),0) FROM listing_credits WHERE kind='purchase'").fetchone()[0]
    used=db.execute("SELECT -coalesce(sum(delta),0) FROM listing_credits WHERE kind='claim'").fetchone()[0]
    return (heading('Управление', '⚙️')
            + f'<b>Трекер · {store.mode()}</b>\nКоллекций · {collections}\nЛотов в очереди · {queued}\n\n'
            + f'<b>Аудитория</b>\nПользователей · {customers}\nПрежних доступов · {active}\n\n'
            + f'<b>Листинги</b>\nКуплено · {sold}\nИспользовано · {used}\nОстаток у клиентов · {sold-used}\n\n'
            + f'<b>Финансы</b>\nОплат · {count}\nСумма · {ton(revenue)} TON\nВыводов ожидает · {pending}\n\n'
            + '<blockquote>/status — состояние трекера\n/list — коллекции\n/add ID Название — подключить\n/remove ID — отключить\n/give ID количество — выдать листинги\n/freeze · /unfreeze — пауза и запуск</blockquote>')


def keyboard():
    return {'inline_keyboard':[
        [button('Обзор',callback='admin:overview'),button('Пользователи',callback='admin:users',emoji='👥')],
        [button('Оплаты',callback='admin:payments'),button('Выводы',callback='admin:withdrawals')],
        [button('Расход запросов',callback='admin:requests',emoji='📊')],
        [button('Заморозить',callback='admin:freeze'),button('Разморозить',callback='admin:unfreeze')],
        back_row()]}


async def register(bot, store, access):
    @bot.on(events.NewMessage(pattern=r'^/(admin|users|payments|withdrawals|requests)(?:@\w+)?$'))
    async def command(event):
        if not allowed(event,access.admins):return
        section=event.pattern_match.group(1)
        await api('sendMessage',chat_id=event.sender_id,text=render(store,section),parse_mode='HTML',reply_markup=keyboard())

    @bot.on(events.CallbackQuery(pattern=rb'^admin:(overview|users|payments|withdrawals|requests|freeze|unfreeze)$'))
    async def clicked(event):
        if not allowed(event,access.admins):
            await event.answer('Доступ только администратору в личке бота.',alert=True);return
        await event.answer()
        section=event.pattern_match.group(1).decode()
        if section in ('freeze','unfreeze'):
            store.set_frozen(section=='freeze')
            section='overview'
        result=await api('editMessageText',chat_id=event.sender_id,message_id=event.message_id,
                        text=render(store,section),parse_mode='HTML',reply_markup=keyboard())
        if not result.get('ok') and 'not modified' not in result.get('description',''):
            await api('sendMessage',chat_id=event.sender_id,text=render(store,section),parse_mode='HTML',reply_markup=keyboard())

    @bot.on(events.NewMessage(pattern=r'^/give(?:@\w+)?(?:\s+(.*))?$'))
    async def give(event):
        if not allowed(event,access.admins):return
        args=(event.pattern_match.group(1) or '').split()
        try:
            if len(args)!=2:raise ValueError('Команда: /give Telegram_ID количество\nНапример: /give 123456789 10')
            result=access.grant_listings(event.sender_id,int(args[0]),int(args[1]),f'bot:{event.sender_id}:{event.id}')
            text=f"Выдано {result['amount']} листингов пользователю {result['uid']}. Доступно: {result['available']}."
            if result['duplicate']:text='Эта выдача уже выполнена. '+text
        except (ValueError,TypeError) as exc:text=str(exc)
        await api('sendMessage',chat_id=event.sender_id,text=text)
