import copy
import time
import unittest
from unittest.mock import patch
from types import SimpleNamespace as NS
from main import Store
from subscriptions import Access, WALLET, NANO, address_raw


class PaymentTests(unittest.TestCase):
    def setUp(self):
        self.store=Store(':memory:');self.access=Access(self.store)
        self.access.touch(100);self.access.touch(200,'ref_100')
    def tx(self,memo,amount=NANO,hash='hash-1'):
        created=self.access.db.execute('SELECT created FROM invoices WHERE memo=?',(memo,)).fetchone()[0]
        return {'hash':hash,'now':int(created+10),'finality':'finalized','emulated':False,
                'description':{'aborted':False,'compute_ph':{'success':True}},
                'in_msg':{'source':'0:'+'1'*64,'destination':address_raw(WALLET),'value':str(amount),'bounced':False,
                          'message_content':{'decoded':{'comment':memo}}}}
    def test_paid_referral_exactly_once_and_timer_starts_on_join(self):
        memo=self.access.new_invoice(200,'day');tx=self.tx(memo)
        self.assertEqual(self.access.settle(tx,now=tx['now']+40),200)
        self.assertIsNone(self.access.settle(tx,now=tx['now']+40))
        self.assertEqual(self.access.balance(100),100_000_000)
        self.assertTrue(self.access.allowed(200))
        row=self.access.db.execute('SELECT until_at,pending_seconds FROM subscriptions WHERE uid=200').fetchone()
        self.assertEqual(row,(None,86400))
        with patch('subscriptions.time.time',return_value=1000):self.access.activate(200)
        self.assertEqual(self.access.db.execute('SELECT until_at,pending_seconds FROM subscriptions WHERE uid=200').fetchone(),(87400,0))
    def test_wrong_amount_bounce_wrong_destination_and_unconfirmed_rejected(self):
        memo=self.access.new_invoice(200,'day');tx=self.tx(memo)
        variants=[]
        x=copy.deepcopy(tx);x['in_msg']['value']='999999999';variants.append(x)
        x=copy.deepcopy(tx);x['in_msg']['bounced']=True;variants.append(x)
        x=copy.deepcopy(tx);x['in_msg']['destination']='0:'+'2'*64;variants.append(x)
        x=copy.deepcopy(tx);x['finality']='pending';variants.append(x)
        x=copy.deepcopy(tx);x['description']['aborted']=True;variants.append(x)
        x=copy.deepcopy(tx);x['in_msg']['message_content']['decoded']['comment']='wrong';variants.append(x)
        for candidate in variants:self.assertIsNone(self.access.settle(candidate,now=tx['now']+40))
        self.assertFalse(self.access.allowed(200))
        self.assertEqual(self.access.balance(100),0)
    def test_late_transaction_does_not_grant_access(self):
        memo=self.access.new_invoice(200,'day');tx=self.tx(memo);tx['now']+=7200
        self.assertIsNone(self.access.settle(tx,now=tx['now']+40))
    def test_hour_price_lifetime_and_no_self_referral(self):
        self.access.touch(300,'ref_300')
        self.assertIsNone(self.access.db.execute('SELECT referrer FROM customers WHERE uid=300').fetchone()[0])
        memo=self.access.new_invoice(200,'hour');tx=self.tx(memo,500_000_000)
        self.access.settle(tx,now=tx['now']+40)
        self.assertEqual(self.access.balance(100),50_000_000)
        memo2=self.access.new_invoice(200,'forever');tx2=self.tx(memo2,5*NANO,'hash-2')
        self.access.settle(tx2,now=tx2['now']+40)
        self.assertEqual(self.access.db.execute('SELECT lifetime FROM subscriptions WHERE uid=200').fetchone()[0],1)
        self.assertEqual(self.access.balance(100),550_000_000)
    def test_first_referrer_is_immutable(self):
        self.access.touch(300);self.access.touch(200,'ref_300')
        self.assertEqual(self.access.db.execute('SELECT referrer FROM customers WHERE uid=200').fetchone()[0],100)
    def test_address_checksum_and_testnet(self):
        self.assertTrue(address_raw(WALLET).startswith('0:'))
        with self.assertRaises(ValueError):address_raw(WALLET[:-1]+'A')
    def test_withdrawal_reserves_balance(self):
        with self.access.db:
            self.access.db.execute('INSERT INTO earnings VALUES (?,?,?)',('e',100,3*NANO))
            self.access.db.execute('INSERT INTO withdrawals(uid,amount,wallet,memo,created) VALUES (?,?,?,?,?)',(100,3*NANO,WALLET,'wd',time.time()))
        self.assertEqual(self.access.balance(100),0)
        with self.access.db:self.access.db.execute("UPDATE withdrawals SET status='rejected'")
        self.assertEqual(self.access.balance(100),3*NANO)


class Bot:
    def __init__(self):self.handlers=[]
    async def get_me(self):return NS(username='testbot')
    def on(self,event):
        def wrap(fn):self.handlers.append(fn);return fn
        return wrap


class MembershipTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.store=Store(':memory:');self.a=Access(self.store);self.bot=Bot();self.calls=[]
        await self.a.register(self.bot)
    async def api(self,method,**params):
        self.calls.append((method,params))
        if method=='getChatMember':return {'ok':True,'result':{'status':'member'}}
        if method=='createChatInviteLink':return {'ok':True,'result':{'invite_link':'https://t.me/+new'}}
        return {'ok':True,'result':{}}
    async def test_expiry_removes_member_but_not_lifetime(self):
        with self.a.db:
            self.a.db.execute('INSERT INTO subscriptions(uid,until_at) VALUES (?,?)',(200,time.time()-1))
            self.a.db.execute('INSERT INTO subscriptions(uid,lifetime) VALUES (?,1)',(300,))
        with patch('subscriptions.api',self.api):await self.a.expire()
        banned=[p['user_id'] for m,p in self.calls if m=='banChatMember']
        self.assertEqual(banned,[200])
        self.assertEqual(self.a.db.execute('SELECT kicked FROM subscriptions WHERE uid=200').fetchone()[0],1)
    async def test_join_link_is_bound_to_payer(self):
        with self.a.db:
            self.a.db.execute('INSERT INTO subscriptions(uid,pending_seconds) VALUES (200,3600)')
            self.a.db.execute('INSERT INTO access_links VALUES (?,?,?,0)',('personal',200,time.time()+3600))
        # Raw join handler is registered after the callback and command handlers.
        from telethon.tl import types
        ev=NS(peer=types.PeerChannel(4229703280),user_id=300,invite=NS(link='personal'))
        with patch('subscriptions.api',self.api):await self.bot.handlers[2](ev)
        self.assertTrue(any(m=='declineChatJoinRequest' for m,_ in self.calls))
        self.calls=[];ev.user_id=200
        with patch('subscriptions.api',self.api):await self.bot.handlers[2](ev)
        self.assertTrue(any(m=='approveChatJoinRequest' for m,_ in self.calls))
        self.assertEqual(self.a.db.execute('SELECT pending_seconds FROM subscriptions WHERE uid=200').fetchone()[0],0)

class AdditionalPaymentTests(PaymentTests):
    def test_active_renewal_adds_duration(self):
        with self.access.db:self.access.db.execute('INSERT INTO subscriptions(uid,until_at) VALUES (200,?)',(time.time()+1000,))
        before=self.access.db.execute('SELECT until_at FROM subscriptions WHERE uid=200').fetchone()[0]
        memo=self.access.new_invoice(200,'hour');tx=self.tx(memo,500_000_000)
        self.access.settle(tx,now=tx['now']+40)
        self.assertEqual(self.access.db.execute('SELECT until_at FROM subscriptions WHERE uid=200').fetchone()[0],before+3600)
    def test_same_hash_cannot_pay_two_invoices(self):
        first=self.access.new_invoice(200,'day');tx=self.tx(first)
        self.access.settle(tx,now=tx['now']+40)
        second=self.access.new_invoice(200,'hour');tx2=self.tx(second)
        self.assertIsNone(self.access.settle(tx2,now=tx2['now']+40))
        self.assertEqual(self.access.balance(100),100_000_000)
