"""One shared, demand-only search; no polling or catalog work without viewers."""
import asyncio
import json
import logging
import secrets
import time

import aiohttp
from telethon import functions,errors
from main import serialize,price_bucket,public_owner,track_see_headers
from market_ui import add_lot
from owner_filters import OutsideHours

log=logging.getLogger('search')
SEE_BATCH_LIMIT = 100
EMPTY_NOTE = 'В проверенных коллекциях подходящих подарков не найдено. Следующий поиск проверит другие коллекции.'

class SearchPaused(Exception):pass


def collection_key(gift):
    # The slug prefix is stable across numbered gifts and display-name variants.
    slug=str(gift.get('slug',''))
    prefix,sep,number=slug.rpartition('-')
    return (prefix if sep and number.isdigit() else str(gift.get('title') or slug)).casefold().replace(' ','')


def diverse_candidates(candidates):
    groups={}
    for gift in sorted(candidates,key=lambda g:price_bucket(g)=='expensive'):
        groups.setdefault(collection_key(gift),[]).append(gift)
    result=[]
    while groups:
        for key in list(groups):
            result.append(groups[key].pop(0))
            if not groups[key]:del groups[key]
    return result


class DemandSearch:
    def __init__(self,user,store,filters):
        self.user=user;self.store=store;self.db=store.db;self.filters=filters
        self.lock=asyncio.Lock();self.task=None;self.catalogue_at=0
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS searches(id TEXT PRIMARY KEY,status TEXT,created REAL,updated REAL,desired INTEGER,checked INTEGER DEFAULT 0,note TEXT DEFAULT '');
        CREATE TABLE IF NOT EXISTS search_lots(search_id TEXT,lot_id INTEGER,PRIMARY KEY(search_id,lot_id));
        CREATE TABLE IF NOT EXISTS search_viewers(search_id TEXT,uid INTEGER,last_seen REAL,PRIMARY KEY(search_id,uid));
        CREATE TABLE IF NOT EXISTS lot_freshness(lot_id INTEGER PRIMARY KEY,checked REAL);
        ''')
        with self.db:self.db.execute("UPDATE searches SET status='paused',note='Поиск остановлен перезапуском. Нажми «Найти» для продолжения.' WHERE status='running'")

    def heartbeat(self,sid,uid):
        with self.db:self.db.execute('INSERT OR REPLACE INTO search_viewers VALUES (?,?,?)',(sid,uid,time.time()))

    def alive(self,sid):
        return self.store.running() and self.store.tracker_source() == 'market' and bool(self.db.execute('SELECT 1 FROM search_viewers WHERE search_id=? AND last_seen>? LIMIT 1',(sid,time.time()-45)).fetchone())

    async def wait(self,sid,seconds):
        end=time.monotonic()+seconds
        while time.monotonic()<end:
            if not self.alive(sid):raise SearchPaused()
            await asyncio.sleep(min(2,max(0,end-time.monotonic())))
        if not self.alive(sid):raise SearchPaused()

    async def start(self,uid):
        async with self.lock:
            if self.store.tracker_source() != 'market':
                raise ValueError('Включён парсинг NFT. Поиск листингов приостановлен.')
            if not self.store.running():
                raise ValueError('Поиск заморожен администратором')
            backoff=self.db.execute("SELECT value FROM settings WHERE key='demand_tg_next'").fetchone()
            if backoff and backoff[0]>time.time():
                raise ValueError(f'Telegram попросил паузу. Повтори через {int(backoff[0]-time.time())+1} сек.')
            current=self.db.execute('SELECT id,status FROM searches ORDER BY created DESC LIMIT 1').fetchone()
            if current and current[1]=='running' and self.task and not self.task.done():
                self.heartbeat(current[0],uid);self.store.bump('search_shared');return current[0]
            sid=secrets.token_urlsafe(16);now=time.time()
            with self.db:self.db.execute('INSERT INTO searches(id,status,created,updated,desired) VALUES (?,?,?,?,10)',(sid,'running',now,now))
            self.heartbeat(sid,uid);self.store.bump('search_started')
            self.task=asyncio.create_task(self.build(sid))
            return sid

    def finish(self,sid,status,note=''):
        with self.db:self.db.execute('UPDATE searches SET status=?,note=?,updated=? WHERE id=?',(status,note,time.time(),sid))

    async def catalogue(self,sid):
        if self.catalogue_at>time.time()-3600:return
        if not self.alive(sid):raise SearchPaused()
        self.store.bump('tg_catalog_requests')
        result=await self.user(functions.payments.GetStarGiftsRequest(hash=0))
        with self.db:
            for gift in result.gifts:
                if not (getattr(gift,'availability_resale',0) or getattr(gift,'upgrade_variants',0) or getattr(gift,'upgrade_stars',None) is not None):continue
                self.db.execute('INSERT INTO collections(id,title,topic,ready) VALUES (?,?,NULL,1) ON CONFLICT(id) DO UPDATE SET title=excluded.title',
                                (gift.id,getattr(gift,'title',None) or str(gift.id)))
        self.catalogue_at=time.time()

    async def discover(self,sid):
        await self.catalogue(sid)
        ids=[r[0] for r in self.db.execute('SELECT id FROM collections WHERE enabled=1 ORDER BY id').fetchall()]
        if not ids:return []
        cursor=self.db.execute("SELECT value FROM settings WHERE key='demand_collection_cursor'").fetchone()
        start=int(cursor[0])%len(ids) if cursor else 0
        candidates=[];seen=set()
        gate=asyncio.Semaphore(2)
        async def page(cid):
            async with gate:
                if not self.alive(sid):raise SearchPaused()
                request = functions.payments.GetResaleStarGiftsRequest(gift_id=cid, offset='', limit=20)
                self.store.bump('tg_market_requests')
                try:
                    return await self.user(request)
                except errors.FloodWaitError as exc:
                    if exc.seconds > 5:
                        raise
                    await self.wait(sid, max(1, exc.seconds))
                    self.store.bump('tg_market_requests')
                    return await self.user(request)
        tasks=[asyncio.create_task(page(ids[(start+i)%len(ids)])) for i in range(min(10,len(ids)))]
        try:
            results=await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                if not task.done():task.cancel()
            await asyncio.gather(*tasks,return_exceptions=True)
        for result in results:
            for raw in result.gifts:
                gift=serialize(raw)
                if gift['slug'] in seen:continue
                seen.add(gift['slug']);candidates.append(gift)
        with self.db:self.db.execute("INSERT OR REPLACE INTO settings VALUES ('demand_collection_cursor',?)",((start+len(results))%len(ids),))
        return diverse_candidates(candidates)

    def has_collection(self,sid,gift):
        key=collection_key(gift)
        return any(collection_key(json.loads(row[0]))==key for row in self.db.execute('SELECT l.payload FROM search_lots sl JOIN lots l ON l.id=sl.lot_id WHERE sl.search_id=?',(sid,)))

    def already_shown(self, slug):
        return self.db.execute(
            "SELECT 1 FROM lots l JOIN search_lots sl ON sl.lot_id=l.id "
            "WHERE json_extract(l.payload,'$.slug') = ? COLLATE NOCASE LIMIT 1", (slug,),
        ).fetchone() is not None

    def publish(self,sid,gift,owner):
        if self.has_collection(sid,gift) or self.already_shown(gift['slug']):return
        existing=self.db.execute("SELECT id,claimed_by FROM lots WHERE json_extract(payload,'$.slug')=? ORDER BY id DESC LIMIT 1",(gift['slug'],)).fetchone()
        if existing:
            if existing[1] is not None:return
            lid=existing[0]
            with self.db:self.db.execute('UPDATE lots SET payload=?,owner=? WHERE id=?',(json.dumps(gift),json.dumps(owner),lid))
        else:lid=add_lot(self.store,gift,owner)
        with self.db:
            self.db.execute('INSERT OR IGNORE INTO search_lots VALUES (?,?)',(sid,lid))
            self.db.execute('INSERT OR REPLACE INTO lot_freshness VALUES (?,?)',(lid,time.time()))
            self.db.execute('UPDATE searches SET updated=? WHERE id=?',(time.time(),sid))
        self.store.bump('listings_found')

    async def precheck(self, sid, gift):
        if self.already_shown(gift['slug']):
            return None
        existing = self.db.execute(
            "SELECT l.claimed_by,l.owner,f.checked FROM lots l LEFT JOIN lot_freshness f "
            "ON f.lot_id=l.id WHERE json_extract(l.payload,'$.slug')=? ORDER BY l.id DESC LIMIT 1",
            (gift['slug'],),
        ).fetchone()
        if existing and existing[0] is not None:
            return None
        cached_owner = json.loads(existing[1]) if existing and (existing[2] or 0) > time.time()-120 else None
        if not gift.get('tg_owner_id') and cached_owner:
            gift['tg_owner_id'] = cached_owner.get('telegramId')
        allowed = False
        if gift.get('tg_owner_id'):
            allowed, reason = await self.filters.check(gift['tg_owner_id'], cached_owner.get('username') if cached_owner else None)
            with self.db:
                self.db.execute('UPDATE searches SET checked=checked+1 WHERE id=?', (sid,))
            if not allowed and reason != 'profile_unresolved':
                self.store.bump('skipped_' + reason)
                return None
        return gift, allowed, cached_owner

    async def build(self,sid):
        original_window=self.filters.active_window
        self.filters.active_window=lambda:self.alive(sid)
        try:
            candidates=await self.discover(sid)
            approved=[]
            candidates = diverse_candidates(candidates)
            for offset in range(0, len(candidates), 3):
                if not self.alive(sid):
                    raise SearchPaused()
                count = self.db.execute('SELECT count(*) FROM search_lots WHERE search_id=?', (sid,)).fetchone()[0]
                if count >= 10 or len(approved) >= SEE_BATCH_LIMIT:
                    break
                tasks = [asyncio.create_task(self.precheck(sid, gift))
                         for gift in candidates[offset:offset+3] if not self.has_collection(sid, gift)]
                try:
                    results = await asyncio.gather(*tasks)
                finally:
                    for task in tasks:
                        if not task.done():
                            task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                if not self.alive(sid):
                    raise SearchPaused()
                for result in results:
                    if result is None:
                        continue
                    gift, allowed, cached_owner = result
                    if self.has_collection(sid, gift):
                        continue
                    if allowed and cached_owner and str(cached_owner.get('telegramId')) == str(gift['tg_owner_id']):
                        self.publish(sid,gift,cached_owner)
                        self.store.bump('see_card_cache_hits')
                        count += 1
                    elif gift.get('unique_id'):
                        approved.append(gift)
                    if count >= 10 or len(approved) >= SEE_BATCH_LIMIT:
                        break
            if approved:
                next_at=self.db.execute("SELECT value FROM settings WHERE key='see_next'").fetchone()
                if next_at and next_at[0]>time.time():
                    with self.db:self.db.execute('UPDATE searches SET note=? WHERE id=?',('Следующая проверка скоро начнётся; готовые карточки уже доступны.',sid))
                    await self.wait(sid,next_at[0]-time.time())
                if not self.alive(sid):raise SearchPaused()
                with self.db:self.db.execute("INSERT OR REPLACE INTO settings VALUES ('see_next',?)",(time.time()+60,))
                self.store.bump('see_requests');self.store.bump('see_batch_requests')
                import os
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=25)) as http:
                    async with http.get('https://kartoshka.free/v1/gifts',
                        params={'ids':','.join(g['unique_id'] for g in approved),'owner_type':'user','on_sale':'true','market':'telegram','limit':SEE_BATCH_LIMIT},
                        headers={'Authorization':'Bearer '+os.environ['SEE_TOKEN']}) as response:
                        track_see_headers(self.store,response.headers)
                        if response.status!=200:
                            self.store.bump('see_http_errors')
                            if response.status==429:
                                with self.db:self.db.execute("INSERT OR REPLACE INTO settings VALUES ('see_next',?)",(time.time()+max(60,int(response.headers.get('Retry-After','60'))),))
                            raise RuntimeError('see.tg HTTP '+str(response.status))
                        data=await response.json()
                if not data.get('ok'):
                    self.store.bump('see_api_errors');raise RuntimeError('see.tg error')
                self.store.bump('see_success')
                result=data['result']
                items=result.get('items',result.get('gifts',[])) if isinstance(result,dict) else result
                if not isinstance(items,list):raise RuntimeError('Invalid see.tg batch')
                indexed = {str(item['id']): item for item in items
                           if isinstance(item, dict) and item.get('id') is not None}
                by_slug = {item['slug'].casefold(): item for item in items
                           if isinstance(item, dict) and isinstance(item.get('slug'), str)}
                async def inspect(gift):
                    if not self.alive(sid):raise SearchPaused()
                    if self.db.execute('SELECT count(*) FROM search_lots WHERE search_id=?',(sid,)).fetchone()[0]>=10:return
                    if self.has_collection(sid,gift):return
                    info=indexed.get(gift['unique_id']) or by_slug.get(gift['slug'].casefold())
                    owner=public_owner(info) if info else None
                    if owner is None:self.store.bump('skipped_see_owner_unknown');return
                    owner_id=owner.get('telegramId')
                    if not owner_id:self.store.bump('skipped_see_owner_unknown');return
                    if gift.get('tg_owner_id') and str(owner_id)!=str(gift['tg_owner_id']):
                        self.store.bump('skipped_owner_changed');return
                    if info.get('onSale') is False:self.store.bump('skipped_delisted');return
                    gift['tg_owner_id']=int(owner_id)
                    allowed,reason=await self.filters.check(owner_id,owner.get('username'))
                    with self.db:self.db.execute('UPDATE searches SET checked=checked+1 WHERE id=?',(sid,))
                    if not allowed:self.store.bump('skipped_'+reason);return
                    if self.db.execute('SELECT count(*) FROM search_lots WHERE search_id=?',(sid,)).fetchone()[0]<10:self.publish(sid,gift,owner)
                # Process price tiers in order; cap concurrency without speculative paid calls.
                for expensive in (False,True):
                    tier=[gift for gift in approved if (price_bucket(gift)=='expensive')==expensive]
                    for offset in range(0,len(tier),3):
                        if self.db.execute('SELECT count(*) FROM search_lots WHERE search_id=?',(sid,)).fetchone()[0]>=10:break
                        tasks=[asyncio.create_task(inspect(gift)) for gift in tier[offset:offset+3]]
                        try:await asyncio.gather(*tasks)
                        finally:
                            for task in tasks:
                                if not task.done():task.cancel()
                            await asyncio.gather(*tasks,return_exceptions=True)
            has_lots = self.db.execute('SELECT 1 FROM search_lots WHERE search_id=? LIMIT 1', (sid,)).fetchone()
            if has_lots:
                self.finish(sid, 'complete', 'Подборка готова. Она общая для всех; следующий поиск проверит другие коллекции.')
            else:
                self.finish(sid, 'empty', EMPTY_NOTE)
        except (SearchPaused,OutsideHours):
            self.finish(sid,'paused','Поиск приостановлен: нет активных зрителей или включена заморозка.')
        except errors.FloodWaitError as exc:
            with self.db:self.db.execute("INSERT OR REPLACE INTO settings VALUES ('demand_tg_next',?)",(time.time()+exc.seconds,))
            self.finish(sid,'paused',f'Telegram попросил паузу. Повтори поиск через {exc.seconds} сек.')
        except Exception as exc:
            log.warning('Поиск: %s',type(exc).__name__)
            self.finish(sid,'failed','Источник временно недоступен. Найденные карточки сохранены.')
        finally:
            self.filters.active_window=original_window

    def result(self,sid,uid):
        row=self.db.execute('SELECT status,desired,checked,note FROM searches WHERE id=?',(sid,)).fetchone()
        if not row:return None
        self.heartbeat(sid,uid)
        lots=[];collections=set()
        for lid,payload,claimed,delivered in self.db.execute('SELECT l.id,l.payload,l.claimed_by,l.delivered FROM search_lots sl JOIN lots l ON l.id=sl.lot_id WHERE sl.search_id=? ORDER BY l.id',(sid,)).fetchall():
            gift=json.loads(payload)
            key=collection_key(gift)
            if key in collections:continue
            collections.add(key)
            lots.append({'id':lid,'title':gift['title'],'num':gift['num'],'slug':gift['slug'],'price':gift['price'],
                         'bucket':price_bucket(gift),'taken':claimed is not None,'mine':claimed==uid,'delivered':bool(delivered)})
        status, desired, checked, note = row
        if status == 'complete' and not lots:
            status, note = 'empty', EMPTY_NOTE
        return {'id':sid,'status':status,'desired':desired,'checked':checked,'note':note,'lots':lots}
