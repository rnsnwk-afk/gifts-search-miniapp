import asyncio,json,time,unittest
from unittest.mock import AsyncMock,MagicMock,patch
import test_miniapp
from demand_search import collection_key,diverse_candidates

class DiversityTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=test_miniapp.MiniAppTests.asyncSetUp
    asyncTearDown=test_miniapp.MiniAppTests.asyncTearDown
    headers=test_miniapp.MiniAppTests.headers
    def gift(self,name,num):return {'title':name,'slug':f'{name}-{num}','unique_id':f'{name}{num}','num':num,'price':'2 TON','amounts':[['TON',2]],'tg_owner_id':None}
    async def test_batch_is_diverse_with_rejected_first_candidate_and_parallel_duplicates(self):
        search=self.server.search;sid='diverse'
        with self.store.db:self.store.db.execute("INSERT INTO searches VALUES (?,'running',?,?,10,0,'')",(sid,time.time(),time.time()))
        search.heartbeat(sid,123)
        gifts=[self.gift(name,n) for name in ['Alpha','Beta','Gamma'] for n in range(1,5)]
        search.discover=AsyncMock(return_value=gifts)
        async def check(uid,username):
            await asyncio.sleep(0)
            return (uid!='1','paid_messages' if uid=='1' else 'passed')
        search.filters.check=AsyncMock(side_effect=check)
        items=[{'id':g['unique_id'],'onSale':True,'owner':{'seeType':'public','telegramId':'1' if g['slug']=='Alpha-1' else '9','name':'Owner','username':'owner'}} for g in gifts]
        class Response:
            status=200;headers={}
            async def __aenter__(self):return self
            async def __aexit__(self,*args):pass
            async def json(self):return {'ok':True,'result':{'items':items}}
        http=MagicMock();http.get.return_value=Response()
        session=MagicMock();session.__aenter__=AsyncMock(return_value=http);session.__aexit__=AsyncMock()
        with patch('demand_search.aiohttp.ClientSession',return_value=session):await search.build(sid)
        result=search.result(sid,123)
        self.assertEqual(result['status'],'complete');self.assertEqual(len(result['lots']),3)
        self.assertEqual(len({collection_key(g) for g in result['lots']}),3)
        self.assertIn('Alpha-2',[g['slug'] for g in result['lots']]);http.get.assert_called_once()
    async def test_publish_and_old_results_never_repeat_collection(self):
        search=self.server.search;owner={'telegramId':'9'}
        search.publish('test',self.gift('Alpha',1),owner)
        search.publish('test',self.gift('Alpha',2),owner)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM search_lots').fetchone()[0],1)
    async def test_previously_shown_slug_is_skipped_in_new_search(self):
        search = self.server.search
        owner = {'telegramId': '9'}
        search.publish('first', self.gift('Alpha', 1), owner)
        self.assertIsNone(await search.precheck('second', self.gift('ALPHA', 1)))
        search.publish('second', self.gift('ALPHA', 1), owner)
        search.publish('second', self.gift('Alpha', 2), owner)
        rows = self.store.db.execute(
            "SELECT json_extract(l.payload,'$.slug') FROM lots l JOIN search_lots sl ON l.id=sl.lot_id "
            "WHERE sl.search_id='second'"
        ).fetchall()
        self.assertEqual(rows, [('Alpha-2',)])

    def test_candidates_take_a_turn_per_collection(self):
        gifts=[self.gift(name,n) for name in ['Alpha','Beta','Gamma'] for n in range(1,21)]
        self.assertEqual([g['slug'] for g in diverse_candidates(gifts)[:3]],['Alpha-1','Beta-1','Gamma-1'])
        self.assertEqual(collection_key(self.gift('ALPHA',2)),collection_key(self.gift('Alpha',1)))
