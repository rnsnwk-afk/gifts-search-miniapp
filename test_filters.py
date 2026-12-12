import unittest
from types import SimpleNamespace as NS
from telethon import functions,types
from owner_filters import OwnerFilters

class FakeUser:
    def __init__(self, paid=0, rating=0, listed=0):
        self.full=NS(send_paid_messages_stars=paid,stars_rating=NS(level=rating))
        self.listed=listed;self.inventory_calls=0
    async def get_input_entity(self,peer):return types.InputPeerUser(peer.user_id,1)
    async def __call__(self,request):
        if isinstance(request,functions.users.GetFullUserRequest):return NS(full_user=self.full)
        self.inventory_calls+=1
        gift=types.StarGiftUnique(id=1,gift_id=1,title='Test',slug='Test-1',num=1,attributes=[],availability_issued=1,availability_total=1,resell_amount=None)
        gifts=[]
        import copy
        for i in range(self.listed):
            item=copy.copy(gift);item.id=i+1;gifts.append(NS(gift=item))
        return NS(gifts=gifts,next_offset=None)

class FilterTests(unittest.IsolatedAsyncioTestCase):
    async def test_boundaries(self):
        for listed,rating,expected in [(7,2,True),(8,2,False),(1,3,False)]:
            self.assertEqual((await OwnerFilters(FakeUser(listed=listed,rating=rating)).check(123))[0],expected)
    async def test_paid_messages_only_ignores_rating_and_inventory(self):
        free = FakeUser(rating=5, listed=10)
        paid = FakeUser(paid=1)
        self.assertEqual(await OwnerFilters(free, paid_messages_only=True).check(123), (True, 'passed'))
        self.assertEqual(await OwnerFilters(paid, paid_messages_only=True).check(123), (False, 'paid_messages'))
        self.assertEqual(free.inventory_calls, 0)

    async def test_paid_messages_short_circuit(self):
        user=FakeUser(paid=1,listed=0)
        self.assertEqual(await OwnerFilters(user).check(123),(False,'paid_messages'))
        self.assertEqual(user.inventory_calls,0)
    async def test_cache_avoids_repeat_requests(self):
        user=FakeUser(listed=6);f=OwnerFilters(user)
        await f.check(123);await f.check(123)
        self.assertEqual(user.inventory_calls,1)
    async def test_taken_card_has_no_listing_or_owner(self):
        from market_ui import group_card
        text=group_card({'title':'Private','num':1,'price':'2 TON','slug':'Private-1'},taken=True)
        self.assertIn('Лот занят',text)
        self.assertNotIn('Private',text)
        self.assertNotIn('t.me',text)

class UsernameResolutionTests(unittest.IsolatedAsyncioTestCase):
    async def test_public_username_resolves_an_uncached_user_id(self):
        class User(FakeUser):
            async def get_input_entity(self,peer):
                if isinstance(peer,types.PeerUser):raise ValueError('not in cache')
                return types.InputPeerUser(123,1)
        user=User(listed=1);f=OwnerFilters(user)
        self.assertEqual(await f.check(123),(False,'profile_unresolved'))
        self.assertEqual(await f.check(123,'public_owner'),(True,'passed'))
        self.assertEqual(user.inventory_calls,1)
