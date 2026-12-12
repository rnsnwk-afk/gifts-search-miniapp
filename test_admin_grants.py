import unittest
from unittest.mock import AsyncMock,patch
from main import Store
from subscriptions import Access
import test_miniapp

class GrantTests(unittest.TestCase):
    def setUp(self):
        self.store=Store(':memory:');self.access=Access(self.store,miniapp=True,credits=True)
        self.admin=next(iter(self.access.admins))
    def test_grant_is_audited_idempotent_and_not_a_purchase(self):
        self.access.touch(100);self.access.touch(123,'ref_100')
        self.access.grant_listings(self.admin,123,10,'request-one')
        self.assertTrue(self.access.allowed(123));self.assertEqual(self.access.available(123),10)
        self.assertTrue(self.access.grant_listings(self.admin,123,10,'request-one')['duplicate'])
        self.assertEqual(self.access.available(123),10);self.assertEqual(self.access.balance(100),0)
        self.assertEqual(self.store.db.execute('SELECT admin_uid,target_uid,amount FROM credit_grants').fetchone(),(self.admin,123,10))
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM invoices').fetchone()[0],0)
        with self.assertRaises(ValueError):self.access.grant_listings(self.admin,456,10,'request-one')
    def test_invalid_and_unauthorized_grants(self):
        for admin,uid,amount in [(1,123,10),(self.admin,0,10),(self.admin,123,-1),(self.admin,123,1.5),(self.admin,123,True),(self.admin,123,100001)]:
            with self.assertRaises(ValueError):self.access.grant_listings(admin,uid,amount,'request-invalid')
        self.assertEqual(self.access.available(123),0)

class GrantApiTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=test_miniapp.MiniAppTests.asyncSetUp
    asyncTearDown=test_miniapp.MiniAppTests.asyncTearDown
    headers=test_miniapp.MiniAppTests.headers
    async def test_admin_route_grants_once_and_rejects_non_admin(self):
        body={'uid':987,'amount':10,'action_id':'api-request-one'}
        r=await self.client.post('/api/admin/grant',json=body,headers=self.headers())
        self.assertEqual(r.status,403)
        admin=next(iter(self.access.admins))
        for _ in range(2):
            r=await self.client.post('/api/admin/grant',json=body,headers=self.headers(admin))
            self.assertEqual(r.status,200)
        self.assertEqual(self.access.available(987),10)
