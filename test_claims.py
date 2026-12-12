import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from main import Store
import market_ui as ui

class FakeBot:
    def __init__(self):self.handlers=[]
    async def get_me(self):return SimpleNamespace(username='testbot')
    def on(self,event):
        def wrap(fn):self.handlers.append(fn);return fn
        return wrap

class ClaimTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.store=Store(':memory:');ui.setup(self.store)
        self.gift={'title':'Example','num':1,'slug':'Example-1','price':'2 TON'}
        self.owner={'seeType':'public','name':'Owner','username':'private_owner'}
        self.lid=ui.add_lot(self.store,self.gift,self.owner,message_id=100)
        self.bot=FakeBot();await ui.register(self.bot,self.store)
        self.calls=[];self.blocked=False
    async def fake_api(self,method,**params):
        self.calls.append((method,params))
        if method=='getChatMember':return {'ok':True,'result':{'status':'member'}}
        if method=='sendMessage' and self.blocked:return {'ok':False,'error_code':403}
        return {'ok':True,'result':{}}
    async def click(self,uid,lid=None):
        async def answer(*args,**kwargs):pass
        e=SimpleNamespace(chat_id=-1002222222222,sender_id=uid,pattern_match=SimpleNamespace(group=lambda n:str(self.lid if lid is None else lid).encode()),query=SimpleNamespace(query_id=42),answer=answer)
        await self.bot.handlers[0](e)
    async def test_only_first_claimant_gets_contact(self):
        with patch.object(ui,'api',self.fake_api):
            await self.click(123);await self.click(456);await self.click(123)
        messages=[p for m,p in self.calls if m=='sendMessage']
        self.assertEqual(len(messages),1)
        self.assertEqual(messages[0]['chat_id'],123)
        self.assertIn('private_owner',messages[0]['text'])
        self.assertNotIn('private_owner',ui.group_card(self.gift))
        self.assertEqual(self.store.db.execute('SELECT claimed_by,delivered FROM lots').fetchone(),(123,1))
    async def test_blocked_private_chat_releases_claim(self):
        self.blocked=True
        with patch.object(ui,'api',self.fake_api):await self.click(123)
        self.assertEqual(self.store.db.execute('SELECT claimed_by,delivered FROM lots').fetchone(),(None,0))
        answers=[p for m,p in self.calls if m=='answerCallbackQuery']
        self.assertIn('start=claim_',answers[-1]['url'])

    async def test_consecutive_claims_ignore_previous_cooldown(self):
        lid2=ui.add_lot(self.store,self.gift,self.owner,message_id=101)
        self.store.db.execute('CREATE TABLE claim_cooldowns(uid INTEGER PRIMARY KEY, next_at REAL)')
        self.store.db.execute('INSERT INTO claim_cooldowns VALUES (123, 9999999999)')
        with patch.object(ui,'api',self.fake_api):
            await self.click(123)
            await self.click(123,lid2)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM lots WHERE delivered=1 AND claimed_by=123').fetchone()[0],2)

    async def test_simultaneous_clicks_can_take_distinct_lots(self):
        import asyncio
        lid2=ui.add_lot(self.store,self.gift,self.owner,message_id=101)
        async def yielding_api(method,**params):
            await asyncio.sleep(0)
            return await self.fake_api(method,**params)
        with patch.object(ui,'api',yielding_api):
            await asyncio.gather(self.click(123),self.click(123,lid2))
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM lots WHERE delivered=1').fetchone()[0],2)

if __name__=='__main__':unittest.main()
