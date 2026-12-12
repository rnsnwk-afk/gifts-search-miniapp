"""Sample Telegram collectible gifts directly."""

import html
import os
import random
import re
import time

import aiohttp

from telethon import errors, functions

from main import public_owner, track_see_headers


def configure(store, slug):
    match = re.fullmatch(r'(?:https://t\.me/nft/)?([A-Za-z0-9]+)-([1-9][0-9]{0,9})', slug)
    if match is None:
        raise ValueError('Укажите ссылку или slug NFT с верхним номером для выборки.')
    prefix, number = match.groups()
    with store.db:
        return bool(store.db.execute('''INSERT INTO nft_cursors VALUES (?, ?)
            ON CONFLICT(prefix) DO UPDATE SET next_number=excluded.next_number
            WHERE next_number != excluded.next_number''', (prefix, int(number) + 1)).rowcount)


async def get_gift(user, slug):
    try:
        result = await user(functions.payments.GetUniqueStarGiftRequest(slug=slug))
    except errors.RPCError as exc:
        if exc.message == 'STARGIFT_SLUG_INVALID':
            return None
        raise
    return result


async def lookup_public_owner(store, http, slug):
    token = os.getenv('SEE_TOKEN')
    if not token:
        return None
    now = time.time()
    next_at = store.db.execute("SELECT value FROM settings WHERE key='see_next'").fetchone()
    if next_at and next_at[0] > now:
        return None
    with store.db:
        store.db.execute("INSERT OR REPLACE INTO settings VALUES ('see_next',?)", (now + 60,))
    store.bump('see_requests')
    try:
        async with http.get('https://kartoshka.free/v1/gift/' + slug,
                            headers={'Authorization': 'Bearer ' + token}) as response:
            track_see_headers(store, response.headers)
            if response.status == 429:
                store.bump('see_rate_limited')
                retry = response.headers.get('Retry-After', '')
                delay = max(60, int(retry)) if retry.isdecimal() else 60
                with store.db:
                    store.db.execute("INSERT OR REPLACE INTO settings VALUES ('see_next',?)",
                                     (time.time() + delay,))
                return None
            if response.status != 200:
                store.bump('see_http_errors')
                return None
            data = await response.json()
    except (aiohttp.ClientError, OSError, TimeoutError, ValueError):
        store.bump('see_transport_errors')
        return None
    result = data.get('result') if isinstance(data, dict) else None
    if not isinstance(result, dict) or not data.get('ok'):
        store.bump('see_api_errors')
        return None
    store.bump('see_success')
    return public_owner(result)


async def scan_random_nfts(user, store, http, filters):
    manual = dict(store.db.execute('SELECT prefix,next_number-1 FROM nft_cursors'))
    prefixes = {prefix.casefold(): (prefix, upper) for prefix, upper in manual.items()}
    for (title,) in store.db.execute('SELECT title FROM collections WHERE enabled=1'):
        if not title:
            continue
        prefix = re.sub(r'[^A-Za-z0-9]', '', title)
        if prefix and not prefix.isdigit():
            prefixes.setdefault(prefix.casefold(), (prefix, None))
    candidates = list(prefixes.values())
    for prefix, upper in random.sample(candidates, min(5, len(candidates))):
        if not store.running() or store.tracker_source() != 'nft':
            return
        if upper is None:
            sample = await get_gift(user, f'{prefix}-1')
            if sample is None:
                continue
            prefix = sample.gift.slug.rsplit('-', 1)[0]
            upper = sample.gift.availability_issued or sample.gift.availability_total
            if not upper:
                continue
        for number in random.sample(range(1, upper + 1), min(3, upper)):
            if not store.running() or store.tracker_source() != 'nft':
                return
            slug = f'{prefix}-{number}'
            if store.db.execute('SELECT 1 FROM nft_published WHERE slug=?', (slug,)).fetchone():
                continue
            result = await get_gift(user, slug)
            if result is None:
                continue
            if not store.running() or store.tracker_source() != 'nft':
                return
            gift = result.gift
            if gift.slug.casefold() != slug.casefold():
                raise ValueError('Telegram returned a different NFT')
            if filters.enforce_profile:
                owner_id = getattr(getattr(gift, 'owner_id', None), 'user_id', None)
                owner = next((user for user in getattr(result, 'users', ()) if user.id == owner_id), None)
                username = getattr(owner, 'username', None)
                if not owner_id:
                    known = await lookup_public_owner(store, http, slug)
                    if not store.running() or store.tracker_source() != 'nft':
                        return
                    if known:
                        telegram_id = str(known.get('telegramId', ''))
                        if (telegram_id.isdecimal() and int(telegram_id) > 0
                                and 'channel' not in (known.get('type'), known.get('seeType'))):
                            owner_id = int(telegram_id)
                            username = known.get('username')
                allowed, reason = await filters.check(owner_id, username)
                if not store.running() or store.tracker_source() != 'nft':
                    return
                if not allowed:
                    store.bump('nft_skipped_' + reason)
                    continue
            title = html.escape(gift.title)
            async with http.post('https://api.telegram.org/bot'+os.environ['BOT_TOKEN']+'/sendMessage',
                                 json={'chat_id': int(os.getenv('NFT_CHAT_ID') or os.environ['CHAT_ID']), 'parse_mode': 'HTML',
                                       'text': f'NFT · <a href="https://t.me/nft/{slug}">{title} #{number}</a>'}) as response:
                if not (await response.json()).get('ok'):
                    break
            with store.db:
                store.db.execute('INSERT OR IGNORE INTO nft_published VALUES (?)', (slug,))
