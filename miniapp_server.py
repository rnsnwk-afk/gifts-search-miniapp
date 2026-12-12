import asyncio
import json
import os
import time
from pathlib import Path
from urllib.parse import quote

from aiohttp import web
from miniapp_auth import validate_init_data
from demand_search import DemandSearch
from subscriptions import PLANS,WALLET,ton,listing_quote,listing_title
from main import price_bucket

USER_KEY=web.RequestKey('telegram_user',dict)
UID_KEY=web.RequestKey('telegram_uid',int)


class MiniAppServer:
    def __init__(self,user,store,filters,access,claim):
        self.store=store;self.db=store.db;self.access=access;self.claim=claim
        self.search=DemandSearch(user,store,filters)
        self.runner=None;self.app=web.Application(middlewares=[self.middleware],client_max_size=32768)
        self.app.add_routes([
            web.get('/health',self.health),web.get('/api/me',self.me),web.post('/api/search',self.find),
            web.get('/api/search/{sid}',self.results),web.post('/api/claim',self.take),
            web.post('/api/search/{sid}/leave',self.leave),
            web.get('/api/my-lots',self.my_lots),web.post('/api/invoice',self.invoice),
            web.get('/api/invoice/{memo}',self.invoice_status),
            web.post('/api/withdraw',self.withdraw),web.get('/api/admin',self.admin),web.post('/api/admin',self.admin_action),
            web.post('/api/admin/grant',self.admin_grant),web.options('/{path:.*}',self.options),web.get('/',self.index),web.get('/{file:app.js|style.css|config.json}',self.asset)])
        self.app.router.add_static('/assets', 'miniapp-site/dist/assets')
        self.inflight={}

    @web.middleware
    async def middleware(self,request,handler):
        origin=request.headers.get('Origin')
        allowed=os.getenv('MINIAPP_ORIGIN',os.getenv('MINIAPP_URL','')).rstrip('/')
        if origin and origin not in (allowed,'http://127.0.0.1:8787','http://localhost:8787'):
            return web.json_response({'error':'Origin запрещён'},status=403)
        try:
            if request.path.startswith('/api/') and request.method!='OPTIONS':
                raw=request.headers.get('Authorization','')
                if not raw.startswith('tma '):raise web.HTTPUnauthorized(reason='Открой Mini App через Telegram')
                try:user,start=validate_init_data(raw[4:],os.environ['BOT_TOKEN'])
                except (ValueError,TypeError,KeyError,json.JSONDecodeError):raise web.HTTPUnauthorized(reason='Авторизация Telegram не подтверждена')
                request[USER_KEY]=user;request[UID_KEY]=user['id']
                self.access.touch(user['id'],start)
                self.access.activate(user['id'])
            response=await handler(request)
        except web.HTTPException as exc:
            response=web.json_response({'error':exc.reason},status=exc.status)
        except (ValueError,TypeError) as exc:
            response=web.json_response({'error':str(exc)},status=400)
        except Exception:
            response=web.json_response({'error':'Не удалось выполнить действие. Попробуй ещё раз.'},status=500)
        if origin:
            response.headers['Access-Control-Allow-Origin']=origin
            response.headers['Vary']='Origin'
            response.headers['Access-Control-Allow-Headers']='Authorization, Content-Type'
            response.headers['Access-Control-Allow-Methods']='GET, POST, OPTIONS'
        response.headers['Cache-Control']='no-store'
        response.headers['X-Content-Type-Options']='nosniff'
        return response

    async def options(self,request):return web.Response(status=204)
    async def health(self,request):return web.json_response({'ok':True,'mode':'demand-only'})
    def require_access(self,uid):
        if not self.access.allowed(uid):raise web.HTTPPaymentRequired(reason='Пополните баланс листингов')

    async def me(self,request):
        uid=request[UID_KEY];user=request[USER_KEY]
        sub=self.db.execute('SELECT until_at,lifetime,pending_seconds FROM subscriptions WHERE uid=?',(uid,)).fetchone()
        refs=self.db.execute('SELECT count(*) FROM customers WHERE referrer=?',(uid,)).fetchone()[0]
        return web.json_response({'user':{'id':uid,'name':user.get('first_name','Пользователь'),'username':user.get('username')},
            'allowed':self.access.allowed(uid),'admin':uid in self.access.admins,'expires':sub[0] if sub else None,
            'billing_mode':'credits' if self.access.credits else 'subscription','listing_balance':self.access.listing_balance(uid),
            'listing_available':self.access.available(uid),'listing_reserved':self.access.held(uid),'unlimited':self.access.exempt(uid),
            'lifetime':bool(sub and sub[1]),'cooldown_until':0,'balance_nano':self.access.balance(uid),
            'referrals':refs,'referral_url':f'https://t.me/{self.access.username}?start=ref_{uid}',
            'frozen':self.store.frozen(),'working':self.store.running(),'work_hours':'круглосуточно',
            'bot_url':f'https://t.me/{self.access.username}','server_time':time.time()})

    async def find(self,request):
        uid=request[UID_KEY];self.require_access(uid)
        sid=await self.search.start(uid)
        return web.json_response(self.search.result(sid,uid))

    async def results(self,request):
        uid=request[UID_KEY];self.require_access(uid)
        result=self.search.result(request.match_info['sid'],uid)
        if result is None:raise web.HTTPNotFound(reason='Поиск не найден')
        return web.json_response(result)

    async def leave(self,request):
        with self.db:
            self.db.execute('DELETE FROM search_viewers WHERE search_id=? AND uid=?',
                            (request.match_info['sid'],request[UID_KEY]))
        return web.json_response({'ok':True})

    async def take(self,request):
        uid=request[UID_KEY]
        data=await request.json();lid=int(data.get('lot_id',0))
        visible=self.db.execute('SELECT 1 FROM search_lots WHERE lot_id=?',(lid,)).fetchone()
        if not visible:raise web.HTTPNotFound(reason='Лот не найден')
        delivered=self.db.execute('SELECT 1 FROM lots WHERE id=? AND claimed_by=? AND delivered=1',(lid,uid)).fetchone()
        if not delivered and not self.access.can_claim(uid,lid):raise web.HTTPPaymentRequired(reason='Листинги закончились. Пополни баланс.')
        text,url=await self.claim(lid,uid)
        row=self.db.execute('SELECT claimed_by,delivered FROM lots WHERE id=?',(lid,)).fetchone()
        ok=bool(row and row[0]==uid and row[1])
        return web.json_response({'ok':ok,'message':text,'open_bot':url,'taken':bool(row and row[0] is not None),
                                  'mine':bool(row and row[0]==uid),'delivered':bool(row and row[1]),'listing_balance':self.access.listing_balance(uid),
                                  'listing_available':self.access.available(uid),'listing_reserved':self.access.held(uid),
                                  'cooldown_until':0},status=200 if ok else 409)

    async def my_lots(self,request):
        uid=request[UID_KEY]
        rows=self.db.execute('SELECT id,payload,delivered FROM lots WHERE claimed_by=? ORDER BY id DESC LIMIT 50',(uid,)).fetchall()
        # Contacts are never exposed through browser APIs, only delivered by the bot.
        result=[]
        for lid,payload,delivered in rows:
            g=json.loads(payload)
            result.append({'id':lid,'title':g['title'],'num':g['num'],'slug':g['slug'],'price':g['price'],'bucket':price_bucket(g),
                           'taken':True,'mine':True,'delivered':bool(delivered)})
        return web.json_response({'lots':result})

    async def invoice(self,request):
        uid=request[UID_KEY];data=await request.json();plan=data.get('plan')
        if 'count' in data:
            if plan is not None:raise ValueError('Выбери количество или готовый пакет')
            count=data['count'];amount=listing_quote(count)
            memo=self.access.new_invoice(uid,count=count);title=listing_title(count)
        else:
            if plan not in self.access.products:raise ValueError('Выбери количество листингов')
            memo=self.access.new_invoice(uid,plan);amount=self.access.products[plan][0];title=self.access.products[plan][2]
        return web.json_response({'memo':memo,'amount_nano':amount,'wallet':WALLET,'title':title,
            'url':f'https://app.tonkeeper.com/transfer/{WALLET}?amount={amount}&text={quote(memo)}'})

    async def withdraw(self,request):
        data=await request.json()
        wid,amount=self.access.request_withdrawal(request[UID_KEY],str(data.get('wallet','')))
        return web.json_response({'id':wid,'amount_nano':amount,'message':f'Заявка №{wid} на {ton(amount)} TON создана. Выплату выполнит администратор.'})

    async def invoice_status(self,request):
        row=self.db.execute('SELECT paid_tx,grant_units,amount FROM invoices WHERE memo=? AND uid=?',
                            (request.match_info['memo'],request[UID_KEY])).fetchone()
        if row is None:raise web.HTTPNotFound(reason='Счёт не найден')
        return web.json_response({'paid':bool(row[0]),'listing_count':row[1],'amount_nano':row[2]})

    def require_admin(self,request):
        if request[UID_KEY] not in self.access.admins:raise web.HTTPForbidden(reason='Доступ только администратору')
    async def admin(self,request):
        self.require_admin(request)
        metrics=dict(self.db.execute('SELECT name,sum(value) FROM request_metrics GROUP BY name').fetchall())
        return web.json_response({'frozen':self.store.frozen(),'metrics':metrics,'mode':'demand-only'})
    async def admin_action(self,request):
        self.require_admin(request);data=await request.json()
        if not isinstance(data.get('frozen'),bool):raise ValueError('Укажи состояние заморозки')
        self.store.set_frozen(data['frozen'])
        return web.json_response({'frozen':self.store.frozen()})

    async def admin_grant(self,request):
        self.require_admin(request)
        data=await request.json()
        return web.json_response(self.access.grant_listings(request[UID_KEY],data.get('uid'),data.get('amount'),data.get('action_id')))

    async def index(self,request):return web.FileResponse('miniapp-site/dist/index.html')
    async def asset(self,request):return web.FileResponse(Path('miniapp-site/dist')/request.match_info['file'])
    async def start(self):
        self.runner=web.AppRunner(self.app,access_log=None);await self.runner.setup()
        await web.TCPSite(self.runner,'127.0.0.1',int(os.getenv('MINIAPP_PORT','8787'))).start()
    async def close(self):
        if self.search.task and not self.search.task.done():
            self.search.task.cancel()
            await asyncio.gather(self.search.task,return_exceptions=True)
        if self.runner:await self.runner.cleanup()
