import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
from market_ui import bot_username

class UsernameTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_mtproto_username_uses_bot_api(self):
        bot=SimpleNamespace(get_me=AsyncMock(return_value=SimpleNamespace(username=None)))
        with patch('market_ui.api',AsyncMock(return_value={'ok':True,'result':{'username':'MainTRagent'}})):
            self.assertEqual(await bot_username(bot),'MainTRagent')
    async def test_missing_username_never_forms_none_link(self):
        bot=SimpleNamespace(get_me=AsyncMock(return_value=SimpleNamespace(username=None)))
        with patch('market_ui.api',AsyncMock(return_value={'ok':True,'result':{}})):
            with self.assertRaises(RuntimeError):await bot_username(bot)
