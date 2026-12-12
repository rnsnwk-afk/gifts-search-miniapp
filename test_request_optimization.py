import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from main import Store, deliver, track_see_headers
from owner_filters import OwnerFilters
from test_filters import FakeUser
from market_ui import setup
from admin_panel import render

class OptimizationTests(unittest.IsolatedAsyncioTestCase):
    def queued(self, owners=(123,123)):
        store=Store(':memory:');setup(store)
        with store.db:
            store.db.execute("INSERT INTO collections(id,title,ready) VALUES (1,'Test',1)")
            store.db.execute("INSERT INTO price_topics VALUES ('cheap',3)")
        store.record(1,[{'slug':f'Test-{i}','title':'Test','num':i,'price':'2 TON','amounts':[['TON',2]],'tg_owner_id':owner} for i,owner in enumerate(owners,1)])
        return store
    def metric(self,store,name):
        return store.db.execute('SELECT coalesce(sum(value),0) FROM request_metrics WHERE name=?',(name,)).fetchone()[0]

    async def test_same_owner_concurrent_checks_use_one_profile_request(self):
        store=Store(':memory:')
        class YieldingUser(FakeUser):
            async def __call__(self,request):
                await asyncio.sleep(0)
                return await super().__call__(request)
        user=YieldingUser(listed=5);filters=OwnerFilters(user,store=store,scope='ayu')
        results=await asyncio.gather(filters.check(123),filters.check('123'),filters.check(123))
        self.assertTrue(all(r[0] for r in results))
        self.assertEqual(user.inventory_calls,1)
        self.assertEqual(self.metric(store,'tg_profile_requests'),1)
        self.assertEqual(self.metric(store,'owner_cache_hits'),2)

    async def test_owner_cache_survives_restart_and_is_scoped_to_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=str(Path(tmp)/'state.db');store=Store(path)
            await OwnerFilters(FakeUser(listed=8),store=store,scope='ayu').check(123)
            store.db.close();store=Store(path)
            user=FakeUser(listed=0)
            result=await OwnerFilters(user,store=store,scope='ayu').check(123)
            self.assertEqual(result,(False,'more_than_seven_nfts'));self.assertEqual(user.inventory_calls,0)
            result=await OwnerFilters(user,store=store,scope='other').check(123)
            self.assertTrue(result[0]);self.assertEqual(user.inventory_calls,1)
            store.db.close()

    async def test_rejection_skips_all_owner_lots_before_see(self):
        store=self.queued();filters=AsyncMock();filters.check.return_value=(False,'paid_messages');http=MagicMock()
        with patch('main.active',return_value=True):await deliver(http,store,filters)
        self.assertEqual(store.db.execute('SELECT sent FROM queue ORDER BY id').fetchall(),[(-1,),(-1,)])
        filters.check.assert_awaited_once_with(123);http.get.assert_not_called();http.post.assert_not_called()
        self.assertEqual(self.metric(store,'skipped_paid_messages'),2)
        self.assertEqual(self.metric(store,'see_requests'),0)

    async def test_waiting_for_see_does_not_recheck_profile(self):
        store=self.queued();filters=AsyncMock();http=MagicMock()
        with store.db:store.db.execute("INSERT INTO settings VALUES ('see_next',?)",(time.time()+60,))
        with patch('main.active',return_value=True):
            await deliver(http,store,filters);await deliver(http,store,filters)
        filters.check.assert_not_called();http.get.assert_not_called()

    def test_hidden_owner_is_rejected_when_queued(self):
        store=self.queued((None,))
        self.assertEqual(store.db.execute('SELECT sent FROM queue').fetchone()[0],-1)
        self.assertEqual(self.metric(store,'skipped_owner_unknown'),1)

    def test_cost_headers_and_local_admin_statistics(self):
        store=self.queued()
        track_see_headers(store,{'X-Request-Cost':'0.00005','X-Free-Remaining':'0'})
        track_see_headers(store,{})
        self.assertEqual(self.metric(store,'see_cost_nano'),50000)
        self.assertEqual(self.metric(store,'see_cost_unknown'),1)
        self.assertIn('Расход запросов',render(store,'requests'))
        self.assertIn('Платные сообщения',render(store,'requests'))

    async def test_success_counts_one_see_request_and_one_publication(self):
        store=self.queued((123,));filters=AsyncMock();filters.check.return_value=(True,'passed')
        class Response:
            status=200;headers={'X-Request-Cost':'0'}
            def __init__(self,data):self.data=data
            async def __aenter__(self):return self
            async def __aexit__(self,*args):pass
            async def json(self):return self.data
        http=MagicMock()
        http.get.return_value=Response({'ok':True,'result':{'gift':{'owner':{'seeType':'public','telegramId':'123','name':'Owner','username':'owner'}}}})
        http.post.return_value=Response({'ok':True,'result':{'message_id':50}})
        with patch('main.active',return_value=True):await deliver(http,store,filters)
        self.assertEqual(self.metric(store,'see_requests'),1)
        self.assertEqual(self.metric(store,'see_success'),1)
        self.assertEqual(self.metric(store,'listings_published'),1)
        self.assertEqual(store.db.execute('SELECT sent FROM queue').fetchone()[0],1)
