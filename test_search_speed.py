import asyncio,time,unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock,patch
from main import Store
from market_ui import setup
from demand_search import DemandSearch

class SearchSpeedTests(unittest.IsolatedAsyncioTestCase):
    async def test_collection_requests_overlap_with_bounded_concurrency(self):
        store=Store(':memory:');setup(store)
        with store.db:
            for cid in range(6):store.db.execute('INSERT INTO collections(id,title,ready) VALUES (?,?,1)',(cid,str(cid)))
        running=0;peak=0;calls=0;pair=asyncio.Event()
        async def rpc(request):
            nonlocal running,peak,calls
            running+=1;calls+=1;peak=max(peak,running)
            if running==2:pair.set()
            await asyncio.wait_for(pair.wait(),1)
            await asyncio.sleep(0)
            running-=1
            return NS(gifts=[])
        search=DemandSearch(rpc,store,NS(active_window=lambda:True));search.catalogue_at=time.time()
        with patch.object(search,'alive',return_value=True):self.assertEqual(await search.discover('test'),[])
        self.assertEqual(calls,6);self.assertEqual(peak,2)
    async def test_cancel_discovery_does_not_leave_source_requests_running(self):
        store=Store(':memory:');setup(store)
        with store.db:
            for cid in range(6):store.db.execute('INSERT INTO collections(id,title,ready) VALUES (?,?,1)',(cid,str(cid)))
        entered=asyncio.Event();running=0
        async def rpc(request):
            nonlocal running
            running+=1;entered.set()
            try:await asyncio.Event().wait()
            finally:running-=1
        search=DemandSearch(rpc,store,NS(active_window=lambda:True));search.catalogue_at=time.time()
        with patch.object(search,'alive',return_value=True):
            task=asyncio.create_task(search.discover('test'));await entered.wait();task.cancel()
            with self.assertRaises(asyncio.CancelledError):await task
        self.assertEqual(running,0)
