import time,unittest
import test_miniapp
from main import Store
from subscriptions import Access,listing_quote,PACKS,WALLET,address_raw

class QuantityBillingTests(unittest.TestCase):
    def setUp(self):
        self.store=Store(':memory:');self.access=Access(self.store,miniapp=True,credits=True)
        self.access.touch(100);self.access.touch(123,'ref_100')
    def test_prices_bounds_and_monotonic_totals(self):
        self.assertEqual(listing_quote(1),50_000_000)
        for _,(amount,count,_) in PACKS.items():self.assertEqual(listing_quote(count),amount)
        amounts=[listing_quote(n) for n in range(1,1001)]
        self.assertTrue(all(a<b for a,b in zip(amounts,amounts[1:])))
        self.assertTrue(all(a%1_000_000==0 for a in amounts))
        self.assertEqual(listing_quote(1000),30_000_000_000)
        for invalid in [0,-1,1001,True,3.5,'10',None]:
            with self.assertRaises(ValueError):listing_quote(invalid)
    def test_custom_invoice_exact_credit_referral_and_duplicate_payment(self):
        memo=self.access.new_invoice(123,count=7)
        self.assertEqual(memo,self.access.new_invoice(123,count=7))
        amount,created,units,kind=self.store.db.execute('SELECT amount,created,grant_units,billing_kind FROM invoices WHERE memo=?',(memo,)).fetchone()
        self.assertEqual((amount,units,kind),(350_000_000,7,'credits'))
        tx={'hash':'custom-tx','now':int(created+10),'finality':'finalized','emulated':False,'description':{'compute_ph':{'success':True},'aborted':False},'in_msg':{'source':'0:'+'1'*64,'destination':address_raw(WALLET),'value':str(amount-1),'bounced':False,'message_content':{'decoded':{'comment':memo}}}}
        self.assertIsNone(self.access.settle(tx,now=tx['now']+40));self.assertEqual(self.access.available(123),0)
        tx['in_msg']['value']=str(amount);self.access.settle(tx,now=tx['now']+40)
        self.assertEqual(self.access.available(123),7);self.assertEqual(self.access.balance(100),35_000_000)
        self.access.settle(tx,now=tx['now']+40);self.assertEqual(self.access.available(123),7)
        self.assertNotEqual(memo,self.access.new_invoice(123,count=8))

class QuantityApiTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=test_miniapp.MiniAppTests.asyncSetUp
    asyncTearDown=test_miniapp.MiniAppTests.asyncTearDown
    headers=test_miniapp.MiniAppTests.headers
    async def test_custom_quantity_server_prices_and_validation(self):
        self.access.credits=True
        r=await self.client.post('/api/invoice',json={'count':31,'amount_nano':1},headers=self.headers())
        data=await r.json();self.assertEqual(r.status,200);self.assertEqual(data['amount_nano'],1_029_000_000)
        self.assertEqual(self.store.db.execute('SELECT grant_units FROM invoices WHERE memo=?',(data['memo'],)).fetchone()[0],31)
        for invalid in [0,1001,True,'10',1.5,None]:
            r=await self.client.post('/api/invoice',json={'count':invalid},headers=self.headers());self.assertEqual(r.status,400)
        r=await self.client.post('/api/invoice',json={'count':10,'plan':'pack100'},headers=self.headers());self.assertEqual(r.status,400)
        r=await self.client.post('/api/invoice',json={'plan':'pack10'},headers=self.headers());self.assertEqual(r.status,200)
