import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from main import Store
from market_scan import MarketScanner


def gift(slug):
    return {'slug':slug,'title':'Test','num':1,'price':'2 TON','amounts':[['TON',2]],'tg_owner_id':123}


class Source:
    def __init__(self,pages):self.pages=pages;self.calls=[]
    async def __call__(self,request):
        self.calls.append((request.gift_id,request.offset))
        result=self.pages[request.offset]
        if isinstance(result,Exception):raise result
        names,following=result
        return NS(gifts=[gift(n) for n in names],next_offset=following)


class MarketScanTests(unittest.IsolatedAsyncioTestCase):
    def store(self,path=':memory:',ready=True):
        s=Store(path)
        with s.db:
            s.db.execute("INSERT OR IGNORE INTO collections(id,title,ready) VALUES (1,'Test',?)",(int(ready),))
            s.db.execute('INSERT OR IGNORE INTO market_scan_state(collection,full_offset,last_full_at) VALUES (1,NULL,?)',(time.time(),))
        return s
    def known(self,s,*slugs):
        with s.db:
            for slug in slugs:s.db.execute('INSERT OR IGNORE INTO seen VALUES (1,?)',(slug,))
    def cursor_errors(self,s):
        row=s.db.execute("SELECT COALESCE(SUM(value),0) FROM request_metrics WHERE name='market_cursor_errors'").fetchone()
        return row[0]
    async def run_scan(self,s,user,**kwargs):
        with patch('main.active',return_value=True),patch('market_scan.asyncio.sleep',new_callable=AsyncMock):
            await MarketScanner(user,s,lambda g:g,**kwargs).run()

    async def test_unchanged_collection_reads_one_page(self):
        s=self.store();self.known(s,'A','B')
        user=Source({'':(['A','B'],'tail'),'tail':(['old'],None)})
        await self.run_scan(s,user)
        self.assertEqual(user.calls,[(1,'')])
        self.assertEqual(s.db.execute('SELECT count(*) FROM queue').fetchone()[0],0)

    async def test_mixed_page_continues_until_all_known_page(self):
        s=self.store();self.known(s,'Known','Boundary')
        user=Source({'':(['Known','New1'],'p2'),'p2':(['New2','Known'],'p3'),'p3':(['Boundary'],'p4')})
        await self.run_scan(s,user)
        self.assertEqual(user.calls,[(1,''),(1,'p2'),(1,'p3')])
        self.assertEqual(s.db.execute('SELECT slug FROM queue ORDER BY id').fetchall(),[('New1',),('New2',)])
        user.calls=[];await self.run_scan(s,user)
        self.assertEqual(user.calls,[(1,'')])
        self.assertEqual(s.db.execute('SELECT count(*) FROM queue').fetchone()[0],2)

    async def test_reconciliation_reuses_head_and_resumes_across_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=str(Path(tmp)/'state.db');s=self.store(path)
            self.known(s,'Head','Old')
            with s.db:s.db.execute('UPDATE market_scan_state SET last_full_at=0')
            source=Source({'':(['Head'],'p2'),'p2':(['Missed'],'p3'),'p3':(['Old'],None)})
            await self.run_scan(s,source,full_page_budget=2)
            self.assertEqual(source.calls,[(1,''),(1,'p2')])
            self.assertEqual(s.db.execute('SELECT full_offset FROM market_scan_state').fetchone()[0],'p3')
            self.assertEqual(s.db.execute('SELECT slug FROM queue').fetchall(),[('Missed',)])
            s.db.close();s=Store(path);source.calls=[]
            await self.run_scan(s,source,full_page_budget=2)
            self.assertEqual(source.calls,[(1,''),(1,'p3')])
            self.assertIsNone(s.db.execute('SELECT full_offset FROM market_scan_state').fetchone()[0])
            self.assertGreater(s.db.execute('SELECT last_full_at FROM market_scan_state').fetchone()[0],0)
            s.db.close()

    async def test_first_baseline_is_silent_and_resumable(self):
        s=self.store(ready=False)
        source=Source({'':(['Old1'],'p2'),'p2':(['Old2'],None)})
        await self.run_scan(s,source,full_page_budget=1)
        self.assertEqual(s.db.execute('SELECT ready FROM collections').fetchone()[0],0)
        self.assertEqual(s.db.execute('SELECT count(*) FROM queue').fetchone()[0],0)
        source.calls=[];await self.run_scan(s,source,full_page_budget=1)
        self.assertEqual(source.calls,[(1,'p2')])
        self.assertEqual(s.db.execute('SELECT ready FROM collections').fetchone()[0],1)
        self.assertEqual(s.db.execute('SELECT count(*) FROM queue').fetchone()[0],0)
        source.pages['']=(['New','Old1'],'p2');source.calls=[]
        await self.run_scan(s,source)
        self.assertEqual(s.db.execute('SELECT slug FROM queue').fetchall(),[('New',)])

    async def test_failure_keeps_last_completed_baseline_page(self):
        s=self.store(ready=False)
        source=Source({'':(['Old1'],'p2'),'p2':RuntimeError('network')})
        await self.run_scan(s,source);self.assertEqual(self.cursor_errors(s),1)
        self.assertEqual(s.db.execute('SELECT full_offset FROM market_scan_state').fetchone()[0],'p2')
        self.assertEqual(s.db.execute('SELECT count(*) FROM seen').fetchone()[0],1)
        self.assertEqual(s.db.execute('SELECT ready FROM collections').fetchone()[0],0)

    async def test_frozen_scanner_does_not_request_pages(self):
        s=self.store();s.set_frozen(True);source=Source({})
        await self.run_scan(s,source)
        self.assertEqual(source.calls,[])

    async def test_cursor_loop_is_rejected(self):
        s=self.store(ready=False);source=Source({'':(['Old'],'p2'),'p2':(['Old'],'p2')})
        await self.run_scan(s,source);self.assertEqual(self.cursor_errors(s),1)
        self.assertEqual(s.db.execute('SELECT ready FROM collections').fetchone()[0],0)

    async def test_failed_fresh_scan_resumes_before_known_head_can_hide_tail(self):
        s=self.store();self.known(s,'Boundary')
        source=Source({'':(['New1'],'p2'),'p2':RuntimeError('network')})
        await self.run_scan(s,source);self.assertEqual(self.cursor_errors(s),1)
        self.assertEqual(s.db.execute('SELECT fast_offset FROM market_scan_state').fetchone()[0],'p2')
        source.pages['p2']=(['New2'],'p3');source.pages['p3']=(['Boundary'],None);source.calls=[]
        await self.run_scan(s,source)
        self.assertEqual(source.calls,[(1,'p2'),(1,'p3'),(1,'')])
        self.assertEqual(s.db.execute('SELECT slug FROM queue ORDER BY id').fetchall(),[('New1',),('New2',)])
        self.assertIsNone(s.db.execute('SELECT fast_offset FROM market_scan_state').fetchone()[0])

    async def test_baseline_budget_does_not_block_other_collections(self):
        s=self.store(ready=False)
        with s.db:s.db.execute("INSERT INTO collections(id,title,ready) VALUES (2,'Other',0)")
        source=Source({'':(['Old'],'p2')})
        await self.run_scan(s,source,full_page_budget=1)
        self.assertEqual(source.calls,[(1,''),(2,'')])
        self.assertEqual(s.db.execute('SELECT count(*) FROM queue').fetchone()[0],0)

    def test_page_data_and_checkpoint_commit_together(self):
        s=self.store()
        def failed_checkpoint(db):
            raise RuntimeError('checkpoint failed')
        with self.assertRaises(RuntimeError):
            s.record(1,[gift('New')],checkpoint=failed_checkpoint)
        self.assertEqual(s.db.execute('SELECT count(*) FROM seen').fetchone()[0],0)
        self.assertEqual(s.db.execute('SELECT count(*) FROM queue').fetchone()[0],0)
