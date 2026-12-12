import asyncio
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from main import Store
from subscriptions import Access,PACKS
from market_ui import register,add_lot
from test_claims import FakeBot

class CreditsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.store=Store(':memory:')
        self.access=Access(self.store,miniapp=True,credits=True)
        self.access.touch(100);self.access.touch(123,'ref_100')
        self.bot=FakeBot()
        self.claim=await register(self.bot,self.store,self.access,group_mode=False)
        self.gift={'title':'Test','slug':'Test-1','num':1,'price':'2 TON','amounts':[['TON',2]]}
        self.owner={'seeType':'public','telegramId':'9','name':'Owner','username':'public_owner'}
    def purchase(self,plan='pack10',hash='tx'):
        memo=self.access.new_invoice(123,plan)
        created=self.store.db.execute('SELECT created FROM invoices WHERE memo=?',(memo,)).fetchone()[0]
        from subscriptions import address_raw,WALLET
        tx={'hash':hash,'now':int(created+10),'finality':'finalized','emulated':False,'description':{'compute_ph':{'success':True},'aborted':False},
            'in_msg':{'source':'0:'+'1'*64,'destination':address_raw(WALLET),'value':str(PACKS[plan][0]),'bounced':False,'message_content':{'decoded':{'comment':memo}}}}
        self.access.settle(tx,now=tx['now']+40)
        return tx
    async def success(self,method,**params):return {'ok':True,'result':{'message_id':1}}
    async def test_purchase_referral_and_repeated_transaction(self):
        tx=self.purchase()
        self.assertEqual(self.access.available(123),10)
        self.assertEqual(self.access.balance(100),50_000_000)
        self.assertIsNone(self.access.settle(tx,now=tx['now']+40))
        self.assertEqual(self.access.available(123),10)
        self.assertEqual(self.access.balance(100),50_000_000)
        self.assertFalse(self.access.legacy_entitled(123))
    async def test_exactly_ten_successful_claims_and_no_eleventh(self):
        self.purchase()
        lids=[add_lot(self.store,{**self.gift,'slug':f'Test-{i}'},self.owner) for i in range(11)]
        with patch('market_ui.api',self.success):
            for i,lid in enumerate(lids[:10]):
                text,_=await self.claim(lid,123)
                self.assertIn('отправлена',text)
                self.assertEqual(self.access.available(123),9-i)
            text,_=await self.claim(lids[10],123)
            self.assertIn('закончились',text)
            text,_=await self.claim(lids[0],123)
            self.assertIn('уже отправлена',text)
        self.assertEqual(self.access.listing_balance(123),0)
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM listing_credits WHERE kind='claim'").fetchone()[0],10)
        self.assertFalse(self.access.allowed(123))
    async def test_failed_delivery_releases_credit_and_lot(self):
        self.purchase();lid=add_lot(self.store,self.gift,self.owner)
        async def failed(method,**kwargs):return {'ok':False,'error_code':403}
        with patch('market_ui.api',failed):await self.claim(lid,123)
        self.assertEqual(self.access.available(123),10);self.assertEqual(self.access.held(123),0)
        self.assertIsNone(self.store.db.execute('SELECT claimed_by FROM lots').fetchone()[0])
    async def test_timeout_holds_without_debit_and_retry_spends_once(self):
        self.purchase();lid=add_lot(self.store,self.gift,self.owner)
        async def failed(method,**kwargs):raise TimeoutError()
        with patch('market_ui.api',failed):await self.claim(lid,123)
        self.assertEqual(self.access.listing_balance(123),10);self.assertEqual(self.access.held(123),1)
        with patch('market_ui.api',self.success):await self.claim(lid,123)
        self.assertEqual(self.access.listing_balance(123),9);self.assertEqual(self.access.held(123),0)
    async def test_one_remaining_credit_cannot_buy_two_concurrent_lots(self):
        self.purchase()
        with self.store.db:self.store.db.execute("INSERT INTO listing_credits VALUES ('adjust',123,-9,'test',NULL,NULL,?)",(time.time(),))
        ids=[add_lot(self.store,{**self.gift,'slug':f'Test-{i}'},self.owner) for i in range(2)]
        async def api(method,**params):
            await asyncio.sleep(0)
            return {'ok':True,'result':{}}
        with patch('market_ui.api',api):await asyncio.gather(*(self.claim(lid,123) for lid in ids))
        self.assertEqual(self.access.listing_balance(123),0)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM lots WHERE delivered=1').fetchone()[0],1)
    async def test_packages_stack_and_do_not_expire(self):
        self.purchase('pack30','tx30');self.purchase('pack100','tx100')
        self.assertEqual(self.access.listing_balance(123),130)
        with patch('subscriptions.time.time',return_value=time.time()+86400*365):
            self.assertTrue(self.access.allowed(123))
            self.assertEqual(self.access.listing_balance(123),130)
    async def test_reservation_survives_reopening_access_object(self):
        self.purchase();self.assertTrue(self.access.reserve_listing(123,999))
        reopened=Access(self.store,miniapp=True,credits=True)
        self.assertEqual(reopened.listing_balance(123),10);self.assertEqual(reopened.available(123),9)
        self.assertTrue(reopened.can_claim(123,999))
