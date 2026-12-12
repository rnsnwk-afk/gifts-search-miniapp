import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch
from main import Store
from subscriptions import Access
from admin_panel import allowed, render, register

class FakeBot:
    def __init__(self):self.handlers=[]
    def on(self,event):
        def wrapper(fn):self.handlers.append(fn);return fn
        return wrapper

class AdminTests(unittest.IsolatedAsyncioTestCase):
    def test_private_admin_only(self):
        self.assertTrue(allowed(NS(sender_id=8662624186,is_private=True),{8662624186}))
        self.assertFalse(allowed(NS(sender_id=1,is_private=True),{8662624186}))
        self.assertFalse(allowed(NS(sender_id=8662624186,is_private=False),{8662624186}))
    async def test_commands_respond_in_private_and_reject_other_users(self):
        store=Store(':memory:');access=Access(store);bot=FakeBot()
        await register(bot,store,access)
        calls=[]
        async def api(method,**params):calls.append((method,params));return {'ok':True}
        event=NS(sender_id=8662624186,is_private=True,pattern_match=NS(group=lambda n:'admin'))
        with patch('admin_panel.api',api):
            await bot.handlers[0](event)
            event.sender_id=1
            await bot.handlers[0](event)
        self.assertEqual(len(calls),1)
        self.assertEqual(calls[0][1]['chat_id'],8662624186)
        for section in ['overview','users','payments','withdrawals']:self.assertTrue(render(store,section))
