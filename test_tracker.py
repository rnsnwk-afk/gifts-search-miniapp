import unittest
from datetime import datetime
from main import Store, active, MSK

class TrackerTests(unittest.TestCase):
    def test_hours(self):
        for hour, minute, expected in [(0,0,True),(11,59,True),(12,0,True),(23,59,True)]:
            self.assertEqual(active(datetime(2026,11,14,hour,minute,tzinfo=MSK)),expected)

    def test_baseline_restart_and_deduplication(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp)/'state.db')
            s = Store(path)
            s.db.execute("INSERT INTO collections(id,title) VALUES (1,'Test')")
            s.db.commit()
            s.record(1,[{'slug':'A-1','amounts':[('TON',2)]}])
            self.assertEqual(s.db.execute('SELECT count(*) FROM queue').fetchone()[0],0)
            s.db.close()
            s = Store(path)
            s.record(1,[{'slug':'A-1','amounts':[('TON',2)]},{'slug':'A-2','amounts':[('TON',2)]}])
            s.record(1,[{'slug':'A-2','amounts':[('TON',2)]}])
            self.assertEqual(s.db.execute('SELECT slug FROM queue').fetchall(),[('A-2',)])
            s.db.close()

if __name__ == '__main__': unittest.main()

class PriceTests(unittest.TestCase):
    def test_price_boundaries(self):
        from main import price_bucket
        for currency, low, high in [('TON',5,50),('STARS',1000,10000)]:
            for amount, expected in [(low-1,'cheap'),(low,'medium'),(high-1,'medium'),(high,'expensive')]:
                self.assertEqual(price_bucket({'amounts':[(currency,amount)]}),expected)

class OwnerTests(unittest.TestCase):
    def test_nested_public_owner(self):
        from main import public_owner
        owner={'seeType':'public','telegramType':'user','name':'Alice','telegramId':'123'}
        self.assertEqual(public_owner({'gift':{'owner':owner}}),owner)

    def test_hidden_name_does_not_identify_owner(self):
        from main import public_owner
        for owner in [None,{}, {'seeType':'hidden','name':'Alice'}, {'name':'скрыт или не указан'}, {'seeType':'user','hidden':True,'name':'Alice'}]:
            self.assertIsNone(public_owner({'gift':{'owner':owner}}))
