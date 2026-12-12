import asyncio
import re
import time
from telethon import functions, types, errors


class OutsideHours(Exception):
    pass


class OwnerFilters:
    def __init__(self, user, active_window=lambda: True, store=None, scope='default', *, enforce_profile=True, paid_messages_only=False):
        self.user = user
        self.enforce_profile = enforce_profile
        self.paid_messages_only = paid_messages_only
        self.cache = {}
        self.active_window = active_window
        self.store = store
        self.scope = f'{scope}:paid' if paid_messages_only else f'{scope}:rating2-inventory7'
        self.locks = {}

    def bump(self, name):
        if self.store is not None:
            self.store.bump(name)

    def cached(self, owner_id):
        cached = self.cache.get(owner_id)
        if cached and cached[0] > time.time():
            return cached[1]
        if self.store is not None:
            row = self.store.db.execute('SELECT allowed,reason,expires FROM owner_checks WHERE scope=? AND owner_id=?',
                                        (self.scope, owner_id)).fetchone()
            if row and row[2] > time.time():
                result = bool(row[0]), row[1]
                self.cache[owner_id] = (row[2], result)
                return result
        return None

    async def check(self, owner_id, username=None):
        if not owner_id:
            return False, 'owner_unknown'
        if not self.enforce_profile:
            return True, 'passed'
        owner_id = int(owner_id)
        async with self.locks.setdefault(owner_id, asyncio.Lock()):
            cached = self.cached(owner_id)
            if cached is not None and not (cached[1]=='profile_unresolved' and username):
                self.bump('owner_cache_hits')
                return cached
            self.bump('owner_checks')
            result = await self.inspect(owner_id, username)
            expires = time.time()+60
            self.cache[owner_id] = (expires, result)
            if self.store is not None:
                with self.store.db:
                    self.store.db.execute('INSERT OR REPLACE INTO owner_checks VALUES (?,?,?,?,?)',
                                          (self.scope,owner_id,int(result[0]),result[1],expires))
            self.bump('owner_passed' if result[0] else 'owner_rejected_'+result[1])
            return result

    async def inspect(self, owner_id, username=None):
        try:
            if not self.active_window():
                raise OutsideHours()
            try:
                peer = await self.user.get_input_entity(types.PeerUser(int(owner_id)))
            except ValueError:
                hint=str(username or '').lstrip('@')
                if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,31}',hint):
                    return False, 'profile_unresolved'
                self.bump('tg_username_resolutions')
                peer = await self.user.get_input_entity(hint)
                if getattr(peer,'user_id',None)!=int(owner_id):
                    return False, 'profile_unavailable'
            if not self.active_window():
                raise OutsideHours()
            self.bump('tg_profile_requests')
            full = (await self.user(functions.users.GetFullUserRequest(id=peer))).full_user
            if (getattr(full, 'send_paid_messages_stars', None) or 0) > 0:
                return False, 'paid_messages'
            if self.paid_messages_only:
                return True, 'passed'
            rating = getattr(full, 'stars_rating', None)
            if rating and rating.level > 2:
                return False, 'rating_above_2'
            owned, offset, offsets = set(), '', set()
            while True:
                if not self.active_window():
                    raise OutsideHours()
                self.bump('tg_inventory_requests')
                result = await self.user(functions.payments.GetSavedStarGiftsRequest(
                    peer=peer, offset=offset, limit=100, exclude_unlimited=True,
                    exclude_upgradable=True, exclude_unupgradable=True, exclude_hosted=True))
                for item in result.gifts:
                    gift = item.gift
                    if isinstance(gift, types.StarGiftUnique):
                        owned.add(gift.id)
                        if len(owned) > 7:
                            return False, 'more_than_seven_nfts'
                offset = getattr(result, 'next_offset', None)
                if not offset:
                    return True, 'passed'
                if offset in offsets:
                    return False, 'incomplete_inventory'
                offsets.add(offset)
                await asyncio.sleep(1)
        except errors.FloodWaitError:
            raise
        except (errors.RPCError, ValueError):
            return False, 'profile_unavailable'
