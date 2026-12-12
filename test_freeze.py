import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch, AsyncMock
from main import Store, MSK, deliver

class FreezeTests(unittest.IsolatedAsyncioTestCase):
    def test_persists_and_allows_day_and_night(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=str(Path(tmp)/'state.db')
            s=Store(path)
            day=datetime(2026,11,14,15,tzinfo=MSK)
            night=datetime(2026,11,14,3,tzinfo=MSK)
            self.assertTrue(s.running(day))
            s.set_frozen(True)
            self.assertFalse(s.running(day));self.assertFalse(s.running(night));s.db.close()
            s=Store(path);self.assertTrue(s.frozen())
            s.set_frozen(False)
            self.assertTrue(s.running(day));self.assertTrue(s.running(night))
            s.db.close()
    async def test_frozen_delivery_does_not_query_sources(self):
        s=Store(':memory:')
        with s.db:
            s.db.execute("INSERT INTO collections(id,title,ready) VALUES (1,'Test',1)")
            s.db.execute("INSERT INTO queue(collection,slug,payload) VALUES (1,'Test-1','{}')")
        s.set_frozen(True)
        http=AsyncMock();filters=AsyncMock()
        with patch('main.active',return_value=True):await deliver(http,s,filters)
        http.get.assert_not_called();http.post.assert_not_called();filters.check.assert_not_called()
        self.assertEqual(s.db.execute('SELECT sent FROM queue').fetchone()[0],0)
