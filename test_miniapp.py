import asyncio
import hashlib
import hmac
import json
import os
import time
import unittest
from types import SimpleNamespace as NS
from urllib.parse import urlencode
from unittest.mock import AsyncMock, MagicMock, patch
from aiohttp.test_utils import TestClient,TestServer
from main import Store
from subscriptions import Access,NANO
from market_ui import register,setup
from miniapp_auth import validate_init_data
from miniapp_server import MiniAppServer
from demand_search import DemandSearch
from test_claims import FakeBot


def signed(uid=123,token='test-token',issued=None):
    values={'auth_date':str(int(time.time()) if issued is None else issued),'user':json.dumps({'id':uid,'first_name':'Test'},separators=(',',':'))}
    secret=hmac.new(b'WebAppData',token.encode(),hashlib.sha256).digest()
    values['hash']=hmac.new(secret,'\n'.join(f'{k}={v}' for k,v in sorted(values.items())).encode(),hashlib.sha256).hexdigest()
    return urlencode(values)

class InitDataTests(unittest.TestCase):
    def test_valid_identity_and_forgery(self):
        self.assertEqual(validate_init_data(signed(),'test-token')[0]['id'],123)
        with self.assertRaises(ValueError):validate_init_data(signed().replace('123','456'),'test-token')
        with self.assertRaises(ValueError):validate_init_data(signed(issued=int(time.time())-90000),'test-token')
        with self.assertRaises(ValueError):validate_init_data(signed()+'&user=other','test-token')
        with self.assertRaises(ValueError):validate_init_data(signed(issued=int(time.time())+3600),'test-token')

class MiniAppTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.store=Store(':memory:');setup(self.store);self.access=Access(self.store,miniapp=True);self.access.username='testbot'
        self.token_patch=patch.dict(os.environ,{'BOT_TOKEN':'test-token','MINIAPP_URL':'https://example.com','MINIAPP_ORIGIN':'https://example.com'})
        self.token_patch.start();self.hours=patch('main.active',return_value=True);self.hours.start()
        with self.store.db:
            for uid in [123,456]:self.store.db.execute('INSERT INTO subscriptions(uid,lifetime) VALUES (?,1)',(uid,))
        self.bot=FakeBot();self.claim=await register(self.bot,self.store,self.access,group_mode=False)
        self.user=AsyncMock();self.server=MiniAppServer(self.user,self.store,AsyncMock(),self.access,self.claim)
        self.client=TestClient(TestServer(self.server.app));await self.client.start_server()
    async def asyncTearDown(self):
        await self.server.close();await self.client.close();self.token_patch.stop();self.hours.stop()
    def headers(self,uid=123):return {'Authorization':'tma '+signed(uid)}
    async def test_signed_identity_retains_subscription_and_rejects_unauthenticated(self):
        response=await self.client.get('/api/me',headers=self.headers());data=await response.json()
        self.assertEqual(data['user']['id'],123);self.assertTrue(data['allowed'])
        response=await self.client.get('/api/me');self.assertEqual(response.status,401)
        self.user.assert_not_called()
    async def test_two_users_share_one_search_and_no_work_before_press(self):
        self.user.assert_not_called()
        wait=asyncio.Event()
        async def build(sid):await wait.wait()
        self.server.search.build=AsyncMock(side_effect=build)
        r1,r2=await asyncio.gather(self.client.post('/api/search',json={'count':10},headers=self.headers()),self.client.post('/api/search',json={'count':10},headers=self.headers(456)))
        a,b=await r1.json(),await r2.json()
        self.assertEqual(a['id'],b['id']);self.server.search.build.assert_awaited_once()
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM searches').fetchone()[0],1)
        self.user.assert_not_called()
    async def test_miniapp_claim_is_exclusive_and_never_calls_group(self):
        gift={'title':'Example','slug':'Example-1','num':1,'price':'2 TON','amounts':[['TON',2]],'tg_owner_id':9}
        owner={'seeType':'public','telegramId':'9','name':'Secret Owner','username':'private_owner'}
        self.server.search.publish('shared',gift,owner)
        lid=self.store.db.execute('SELECT lot_id FROM search_lots').fetchone()[0]
        calls=[]
        async def api(method,**params):
            calls.append((method,params));await asyncio.sleep(0);return {'ok':True,'result':{}}
        with patch('market_ui.api',api):
            r1,r2=await asyncio.gather(self.client.post('/api/claim',json={'lot_id':lid},headers=self.headers()),self.client.post('/api/claim',json={'lot_id':lid},headers=self.headers(456)))
        self.assertEqual(sorted([r1.status,r2.status]),[200,409])
        self.assertEqual([method for method,_ in calls],['sendMessage'])
        self.assertIn('private_owner',calls[0][1]['text'])
        data=await (await self.client.get('/api/my-lots',headers=self.headers())).json()
        self.assertNotIn('private_owner',json.dumps(data))
    async def test_unpaid_search_is_rejected_before_source_calls(self):
        response=await self.client.post('/api/search',json={},headers=self.headers(789))
        self.assertEqual(response.status,402);self.user.assert_not_called()
    async def test_origin_and_admin_permissions(self):
        response=await self.client.get('/api/me',headers={**self.headers(),'Origin':'https://evil.example'})
        self.assertEqual(response.status,403)
        response=await self.client.post('/api/admin',json={'frozen':True},headers=self.headers())
        self.assertEqual(response.status,403);self.assertFalse(self.store.frozen())
    async def test_no_viewers_means_no_further_source_work(self):
        sid='empty'
        with self.store.db:self.store.db.execute("INSERT INTO searches(id,status,created,updated,desired) VALUES (?,'running',?,?,10)",(sid,time.time(),time.time()))
        await self.server.search.build(sid)
        self.user.assert_not_called()
        self.assertEqual(self.store.db.execute('SELECT status FROM searches').fetchone()[0],'paused')
    async def test_expired_miniapp_subscription_never_kicks_group_member(self):
        with self.store.db:self.store.db.execute('INSERT INTO subscriptions(uid,until_at) VALUES (789,?)',(time.time()-1,))
        calls=[]
        async def api(method,**params):calls.append(method);return {'ok':True,'result':{}}
        with patch('subscriptions.api',api):await self.access.expire()
        self.assertEqual(calls,['sendMessage'])

    async def test_full_batch_can_find_owners_beyond_first_ten_candidates(self):
        search=self.server.search
        sid='batch'
        with self.store.db:self.store.db.execute("INSERT INTO searches(id,status,created,updated,desired) VALUES (?,'running',?,?,10)",(sid,time.time(),time.time()))
        search.heartbeat(sid,123)
        candidates=[{'title':f'Collection{i}','slug':f'Collection{i}-{i}','unique_id':str(1000+i),'num':i,'price':'2 TON','amounts':[['TON',2]],'tg_owner_id':9} for i in range(1,106)]
        search.discover=AsyncMock(return_value=candidates)
        search.filters.check=AsyncMock(return_value=(True,'passed'))
        search.wait=AsyncMock()
        class Response:
            status=200;headers={'X-Request-Cost':'0.00005'}
            async def __aenter__(self):return self
            async def __aexit__(self,*args):pass
            async def json(self):return {'ok':True,'result':{'items':[{'slug':f'Collection{i}-{i}','onSale':True,'owner':{'seeType':'public','telegramId':'9','name':'Owner','username':'owner'}} for i in range(91,101)]}}
        http=MagicMock();http.get.return_value=Response()
        session=MagicMock();session.__aenter__=AsyncMock(return_value=http);session.__aexit__=AsyncMock()
        with patch('demand_search.aiohttp.ClientSession',return_value=session):await search.build(sid)
        http.get.assert_called_once()
        self.assertEqual(len(http.get.call_args.kwargs['params']['ids'].split(',')),100)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM search_lots').fetchone()[0],10)
        self.assertEqual(self.store.db.execute('SELECT status FROM searches').fetchone()[0],'complete')

    async def test_rejected_candidates_never_call_see_batch(self):
        search=self.server.search;sid='rejected'
        with self.store.db:self.store.db.execute("INSERT INTO searches(id,status,created,updated,desired) VALUES (?,'running',?,?,10)",(sid,time.time(),time.time()))
        search.heartbeat(sid,123)
        search.discover=AsyncMock(return_value=[{'title':'Test','slug':'Test-1','unique_id':'111','num':1,'price':'2 TON','amounts':[['TON',2]],'tg_owner_id':9}])
        search.filters.check=AsyncMock(return_value=(False,'paid_messages'))
        with patch('demand_search.aiohttp.ClientSession') as http:await search.build(sid)
        http.assert_not_called()
        self.assertEqual(self.store.db.execute('SELECT status FROM searches').fetchone()[0],'empty')

    async def test_leaving_search_removes_only_own_viewer_and_stops_when_last_leaves(self):
        search=self.server.search;sid='leaving'
        search.heartbeat(sid,123);search.heartbeat(sid,456)
        response=await self.client.post('/api/search/leaving/leave',json={},headers=self.headers())
        self.assertEqual(response.status,200)
        self.assertTrue(search.alive(sid))
        await self.client.post('/api/search/leaving/leave',json={},headers=self.headers(456))
        self.assertFalse(search.alive(sid))

    async def test_missing_telegram_owner_is_resolved_by_batch_not_silently_discarded(self):
        search=self.server.search;sid='unknown-owner'
        with self.store.db:self.store.db.execute("INSERT INTO searches(id,status,created,updated,desired) VALUES (?,'running',?,?,10)",(sid,time.time(),time.time()))
        search.heartbeat(sid,123)
        search.discover=AsyncMock(return_value=[{'title':'Test','slug':'Test-1','unique_id':'111','num':1,'price':'2 TON','amounts':[['TON',2]],'tg_owner_id':None}])
        search.filters.check=AsyncMock(return_value=(True,'passed'));search.wait=AsyncMock()
        class Response:
            status=200;headers={}
            async def __aenter__(self):return self
            async def __aexit__(self,*args):pass
            async def json(self):return {'ok':True,'result':{'items':[{'id':'111','onSale':True,'owner':{'seeType':'public','telegramId':'9','name':'Owner','username':'owner'}}]}}
        http=MagicMock();http.get.return_value=Response()
        session=MagicMock();session.__aenter__=AsyncMock(return_value=http);session.__aexit__=AsyncMock()
        with patch('demand_search.aiohttp.ClientSession',return_value=session):await search.build(sid)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM search_lots').fetchone()[0],1)
        search.filters.check.assert_awaited_once_with('9','owner')

    async def test_credit_invoice_and_zero_balance_search_gate(self):
        self.access.credits=True
        with self.store.db:self.store.db.execute('DELETE FROM subscriptions WHERE uid=123')
        response=await self.client.post('/api/invoice',json={'plan':'pack10'},headers=self.headers())
        data=await response.json()
        self.assertEqual(response.status,200);self.assertEqual(data['amount_nano'],500_000_000)
        status=await self.client.get('/api/invoice/'+data['memo'],headers=self.headers())
        self.assertFalse((await status.json())['paid'])
        other=await self.client.get('/api/invoice/'+data['memo'],headers=self.headers(456))
        self.assertEqual(other.status,404)
        self.assertEqual(self.store.db.execute('SELECT grant_units,billing_kind FROM invoices').fetchone(),(10,'credits'))
        response=await self.client.post('/api/search',json={},headers=self.headers())
        self.assertEqual(response.status,402);self.user.assert_not_called()

    async def test_last_credit_and_repeat_claim_are_idempotent_through_api(self):
        self.access.credits=True
        with self.store.db:
            self.store.db.execute('DELETE FROM subscriptions WHERE uid=123')
            self.store.db.execute("INSERT INTO listing_credits VALUES ('fixture',123,1,'test',NULL,NULL,?)",(time.time(),))
        gift={'title':'Example','slug':'Example-1','num':1,'price':'2 TON','amounts':[['TON',2]],'tg_owner_id':9}
        owner={'seeType':'public','telegramId':'9','name':'Owner','username':'owner'}
        self.server.search.publish('shared',gift,owner)
        lid=self.store.db.execute('SELECT lot_id FROM search_lots').fetchone()[0]
        calls=[]
        async def api(method,**params):
            calls.append(method)
            return {'ok':True,'result':{}}
        with patch('market_ui.api',api):
            response=await self.client.post('/api/claim',json={'lot_id':lid},headers=self.headers())
            self.assertEqual(response.status,200)
            self.assertEqual((await response.json())['listing_available'],0)
            repeat=await self.client.post('/api/claim',json={'lot_id':lid},headers=self.headers())
            self.assertEqual(repeat.status,200)
        self.assertEqual(calls,['sendMessage'])
        self.assertEqual(self.access.listing_balance(123),0)
