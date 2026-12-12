"""Incremental marketplace polling with resumable baseline and reconciliation."""
import asyncio
import logging
import time

from telethon import functions

log = logging.getLogger('tracker')


class ScanPaused(Exception):
    pass


class MarketScanner:
    def __init__(self, user, store, serialize, full_interval=3600, full_page_budget=3, active_window=None):
        self.user = user
        self.store = store
        self.serialize = serialize
        self.full_interval = full_interval
        self.full_page_budget = full_page_budget
        self.active_window = active_window or store.running
        self.requested = False

    async def page(self, cid, offset, pages):
        if not self.active_window():
            raise ScanPaused()
        if offset in pages:
            self.store.bump('market_page_reused')
            return pages[offset]
        if self.requested:
            await asyncio.sleep(1)
            if not self.active_window():
                raise ScanPaused()
        self.requested = True
        self.store.bump('tg_market_requests')
        result = await self.user(functions.payments.GetResaleStarGiftsRequest(
            gift_id=cid, offset=offset, limit=100))
        if not self.active_window():
            raise ScanPaused()
        gifts = [self.serialize(gift) for gift in result.gifts]
        following = getattr(result, 'next_offset', None) or None
        if following == offset:
            raise RuntimeError('Повтор курсора рынка')
        pages[offset] = gifts, following
        return pages[offset]

    def known(self, cid, gifts):
        slugs = [gift['slug'] for gift in gifts]
        if not slugs:
            return set()
        placeholders = ','.join('?' for _ in slugs)
        return {row[0] for row in self.store.db.execute(
            f'SELECT slug FROM seen WHERE collection=? AND slug IN ({placeholders})', (cid,*slugs))}

    async def fresh(self, cid, pages, offset=''):
        self.store.bump('market_fast_scans')
        visited = set()
        while self.active_window():
            if offset in visited:
                raise RuntimeError('Цикл курсоров рынка')
            visited.add(offset)
            gifts, following = await self.page(cid, offset, pages)
            known = self.known(cid, gifts)
            # Compare before inserting: a mixed known/new page must not stop the scan.
            all_known = bool(gifts) and all(gift['slug'] in known for gift in gifts)
            self.store.record(cid, gifts, checkpoint=lambda db: db.execute(
                'INSERT INTO market_scan_state(collection,fast_offset) VALUES (?,?) '
                'ON CONFLICT(collection) DO UPDATE SET fast_offset=excluded.fast_offset',
                (cid,None if all_known or following is None else following)))
            if all_known:
                self.store.bump('market_fast_stops')
                return
            if following is None:
                return
            offset = following

    async def full_chunk(self, cid, pages, baseline=False):
        db = self.store.db
        row = db.execute('SELECT full_offset,last_full_at FROM market_scan_state WHERE collection=?',(cid,)).fetchone()
        offset, last_full = row if row else (None,0)
        if offset is None:
            if not baseline and time.time()-last_full < self.full_interval:
                return
            offset = ''
            with db:
                db.execute('INSERT INTO market_scan_state(collection,full_offset,last_full_at) VALUES (?,?,?) '
                           'ON CONFLICT(collection) DO UPDATE SET full_offset=excluded.full_offset', (cid,offset,last_full))
        visited = set()
        for _ in range(self.full_page_budget):
            if not self.active_window():
                return
            if offset in visited:
                raise RuntimeError('Цикл курсоров сверки')
            visited.add(offset)
            gifts, following = await self.page(cid, offset, pages)
            if following in visited:
                raise RuntimeError('Повтор курсора сверки')
            # Baseline pages are stored silently; ready is set only at the end.
            self.store.record(cid, gifts, complete=following is None, checkpoint=lambda db: db.execute(
                'UPDATE market_scan_state SET full_offset=?,last_full_at=? WHERE collection=?',
                (following,time.time() if following is None else last_full,cid)))
            self.store.bump('market_baseline_pages' if baseline else 'market_full_pages')
            if following is None:
                self.store.bump('market_full_completed')
                return
            offset = following

    async def run(self):
        rows = self.store.db.execute('SELECT id,ready FROM collections WHERE enabled=1 ORDER BY id').fetchall()
        try:
            for cid, ready in rows:
                if not self.active_window():
                    return
                pages = {}
                try:
                    if not ready:
                        await self.full_chunk(cid, pages, baseline=True)
                    else:
                        pending = self.store.db.execute('SELECT fast_offset FROM market_scan_state WHERE collection=?',(cid,)).fetchone()
                        if pending and pending[0] is not None:
                            self.store.bump('market_fast_resumes')
                            await self.fresh(cid, pages, pending[0])
                        await self.fresh(cid, pages)
                        await self.full_chunk(cid, pages)
                except RuntimeError as exc:
                    self.store.bump('market_cursor_errors')
                    log.warning('Рынок: сбой курсора коллекции %s: %s', cid, exc)
        except ScanPaused:
            return
