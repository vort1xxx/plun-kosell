"""Paid-deal fulfillment, with durable idempotency and scoped delivery."""
import asyncio,re,time,secrets
from datetime import datetime,timezone
from decimal import Decimal
from logging import getLogger
from threading import Event,Lock,Thread
from uuid import uuid4
from playerokapi.enums import ItemDealDirections,ItemDealStatuses,ItemStatuses
from plbot.playerokbot import get_playerok_bot
from tgbot.telegrambot import get_telegram_bot,get_telegram_bot_loop
from settings import Settings as MainSettings
from . import storage as store
from .api import Client,ApiError,integer,money,uid
from .redaction import supported

log=getLogger('kosell');ACTIVE=Event();STOP=Event();TICK=Lock();RUN=Lock();thread=None
PAID=(ItemDealStatuses.PAID,ItemDealStatuses.PENDING)
ACCESS=PAID+(ItemDealStatuses.SENT,ItemDealStatuses.CONFIRMED,ItemDealStatuses.CONFIRMED_AUTOMATICALLY)
RESELLER={'reseller','admin','founder'}
PENDING={'READY','ATTEMPTING','PREPARING','FINISHING'}

def notify(text):
    log.warning('%s',text)
    try:
        bot,loop=get_telegram_bot(),get_telegram_bot_loop()
        for u in MainSettings.get('config').get('telegram',{}).get('bot',{}).get('signed_users',[]):
            if bot and loop:asyncio.run_coroutine_threadsafe(bot.bot.send_message(chat_id=u,text=text),loop)
    except Exception:log.warning('KoSell: уведомление не отправлено')

def ident(v):return str(v) if v is not None else ''
def objid(v):return ident(getattr(v,'id',None))
def official(bot):return supported() and bool(getattr(getattr(bot,'account',None),'api_key',None))

def eligible(d,bot,statuses=PAID):
    return (official(bot) and getattr(d,'direction',None)==ItemDealDirections.OUT and getattr(d,'status',None) in statuses
            and not getattr(d,'has_problem',False) and getattr(d,'is_automated',False) is not True and objid(getattr(d,'user',None)) not in ('',objid(bot.account))
            and objid(getattr(getattr(d,'item',None),'user',None))==objid(bot.account)
            and getattr(d,'quantity',1) in (None,1))

def owned(item,account):return getattr(item,'status',None)==ItemStatuses.APPROVED and objid(getattr(item,'user',None))==objid(account) and bool(objid(item))

def expected_mode(item,kind):
    # Require explicit advertised mode and exclude fully transferred accounts.
    typ=getattr(item,'obtaining_type',None);cat=getattr(item,'category',None)
    txt=' '.join(str(x or '') for x in (getattr(typ,'name',''),getattr(cat,'name',''),getattr(cat,'obtaining',''))).casefold()
    if kind=='rental':return ('аренд' in txt or 'rental' in txt or 'rent ' in txt or txt.strip()=='rent') and 'оффлайн' not in txt
    return ('оффлайн' in txt or 'офлайн' in txt or 'offline' in txt)

def binding(c,iid):
    rows=[r for r in c['mappings'] if r.get('item_id')==iid]
    return rows[0] if len(rows)==1 else None

def conflict(iid):
    try:
        from core.autobump_groups.worker import holdboost_configuration
        if any(ident(r.get('item_id'))==iid for r in holdboost_configuration().get('boost_mappings',[])):return True
    except (ImportError,OSError):pass
    try:
        from modules.steamawards_module.storage import config
        if binding(config(),iid):return True
    except (ImportError,OSError):pass
    return False

def state(did,**changes):
    with store.LOCK:
        all=store.orders();r=all.get(did)
        if r is None:return False
        if r.get('status')=='ROLLED_BACK':
            for k in ('rental_uid','issue_id','rental_number'):
                if k in changes:r[k]=changes[k]
            store.save_orders(all);return False
        r.update(changes,updated_at=int(time.time()));store.save_orders(all);return True

def fail(did,reason,status='MANUAL'):
    if state(did,status=status,reason=reason):notify(f'KoSell: сделка {did}: {reason}')

def fresh(bot,did,row,statuses=PAID):
    d=bot.account.get_deal(did)
    if getattr(d,'status',None)==ItemDealStatuses.ROLLED_BACK:
        state(did,status='ROLLED_BACK');return None
    if not eligible(d,bot,statuses) or objid(d)!=did or objid(bot.account)!=row['seller_id'] or objid(d.user)!=row['buyer_id'] or objid(d.chat)!=row['chat_id'] or objid(d.item)!=row['item_id']:
        return None
    return d

def client_for(cfg,row=None):
    client=Client(cfg['api_key'],cfg['base']);balance=client.balance()
    if balance['user_id']!=cfg.get('owner') or (row and (balance['user_id']!=row['provider_owner'] or cfg['base']!=row['base'])):raise ApiError(code='owner_mismatch')
    return client,balance

async def on_new_deal(bot,event):
    if not ACTIVE.is_set() or not eligible(event.deal,bot):return
    did=objid(event.deal);iid=objid(event.deal.item)
    if not did or not iid:return
    cfg=store.config();r=binding(cfg,iid)
    if not r:return
    snapshot=dict(r)
    if conflict(iid):notify(f'KoSell: конфликт привязок лота {iid}');return
    try:d=await asyncio.to_thread(bot.account.get_deal,did)
    except Exception:return notify(f'KoSell: не удалось проверить оплату {did}')
    if not eligible(d,bot) or objid(d)!=did or objid(d.item)!=iid or objid(d.user)!=objid(event.deal.user) or objid(d.chat)!=objid(event.chat):return
    if not expected_mode(d.item,r['kind']):
        # Deal item may omit category/obtaining; fetch owned listing and verify advertised type.
        try:item=await asyncio.to_thread(bot.account.get_item,id=iid)
        except Exception:return notify(f'KoSell: категория лота {iid} не подтверждена')
        if objid(item)!=iid or objid(item.user)!=objid(bot.account) or not expected_mode(item,r['kind']):return notify(f'KoSell: способ передачи лота {iid} не совпадает')
    with store.LOCK:
        rows=store.orders();cfg=store.config();r=binding(cfg,iid)
        if did in rows or not r or r!=snapshot:return
        row={'status':'READY' if r.get('enabled') is True else 'SKIPPED_DISABLED','seller_id':objid(bot.account),'buyer_id':objid(d.user),'chat_id':objid(d.chat),'item_id':iid,'plan':dict(r),'provider_owner':cfg.get('owner'),'base':cfg['base'],'operation':str(uuid4()),'buyer_ref':store.buyer_ref(objid(bot.account),objid(d.user)), 'public_ref':secrets.token_hex(6),'created_at':int(time.time()),'attempts':0}
        rows[did]=row;store.save_orders(rows)
    if row['status']=='SKIPPED_DISABLED':notify(f'KoSell: привязка выключена, сделка {did}')

async def rollback(bot,event):
    did=objid(event.deal)
    if did in store.orders():state(did,status='ROLLED_BACK')

def preflight(client,balance,row):
    p=row['plan'];product=integer(p['product_id'])
    if p['kind']=='rental':
        currency=p['currency'];hours=integer(p['hours']);item=client.rental_product(product,currency)
        if not item or type(item.get('available_accounts')) is not int or item['available_accounts']<1:raise ApiError(code='no_accounts')
        if not integer(item['min_hours'])<=hours<=integer(item['max_hours']):raise ApiError(code='invalid_duration')
        quote=client.rental_quote(product,hours,currency)
        if quote>money(p['cap'],True):raise ApiError(code='price_changed')
        if quote>money(balance.get('balance_'+currency.lower())):raise ApiError(code='insufficient_balance')
    elif p['kind']=='offline':
        if balance['role'].lower() not in RESELLER:raise ApiError(code='reseller_required')
        if client.subscription().get('active') is not True:raise ApiError(code='subscription_required')
        game=next((x for x in client.offline_catalog(row['buyer_ref']) if x.get('id')==product),None)
        if not game or game.get('available') is not True:raise ApiError(code='no_accounts')
        if game.get('is_denuvo') is True and game.get('received') is True:raise ApiError(code='account_already_issued')
    else:raise ApiError(code='invalid_kind')

def validate_offline(v,row):
    if not isinstance(v,dict) or v.get('buyer_ref')!=row['buyer_ref'] or v.get('committed') is not True:raise ApiError(code='invalid_scope')
    a=v.get('account');attempt=v.get('attempt')
    if not isinstance(a,dict) or a.get('buyer_ref')!=row['buyer_ref'] or a.get('product_id')!=row['plan']['product_id']:raise ApiError(code='invalid_scope')
    issue=integer(a.get('id'))
    if not isinstance(attempt,dict) or attempt.get('issue_id')!=issue or attempt.get('kind')!='issue' or attempt.get('idempotency_key')!=row['operation'] or attempt.get('buyer_ref')!=row['buyer_ref'] or attempt.get('product_id')!=row['plan']['product_id']:raise ApiError(code='invalid_scope')
    return issue

def submit(client,row):
    p=row['plan']
    if p['kind']=='rental':
        v=client.rent(p['product_id'],p['hours'],p['currency'],p['cap'],row['operation'])
        if v.get('product_id')!=p['product_id'] or v.get('duration_hours')!=p['hours'] or v.get('currency_used')!=p['currency']:raise ApiError(code='invalid_response')
        paid=money(v.get('price_rub') if p['currency']=='RUB' else v.get('price_paid'))
        if paid>money(p['cap'],True):raise ApiError(code='invalid_response')
        uid(v.get('rental_uid'))
        return {'rental_uid':v['rental_uid'],'rental_number':v.get('rental_number'),'expires_at':v.get('expires_at'),'verified':v.get('delivery') is not None,'provider_price':str(paid)}
    # Query the same scoped recorded attempt first after an uncertain response.
    if row['attempts']>1:
        old=client.attempt(row['buyer_ref'],row['operation'])
        if old.get('committed') is True:return {'issue_id':validate_offline(old,row)}
        if old.get('committed') is not False:raise ApiError(code='invalid_response')
    v=client.issue(p['product_id'],row['buyer_ref'],row['operation'])
    # Normal issue response may omit committed/attempt fields; reconcile via documented attempt lookup.
    return {'issue_id':validate_offline(client.attempt(row['buyer_ref'],row['operation']),row)}

def expire_ok(v):
    try:d=datetime.fromisoformat(v.replace('Z','+00:00'));return d.tzinfo is not None and d>datetime.now(timezone.utc)
    except (ValueError,TypeError,AttributeError):return False

def active_rental(client,row):
    v=client.active_rentals()
    if not isinstance(v,list):return False
    return any(isinstance(x,dict) and x.get('rental_uid')==row['rental_uid'] and x.get('product_id')==row['plan']['product_id'] and x.get('duration_hours')==row['plan']['hours'] and expire_ok(x.get('expires_at')) and type(x.get('time_remaining_seconds')) is int and x['time_remaining_seconds']>0 for x in v)

def delivery_credentials(client,row):
    if row['plan']['kind']=='rental':
        if not expire_ok(row.get('expires_at')):raise ApiError(code='rental_inactive')
        if row.get('verified'):
            v=client.delivery(row['rental_uid'])
            if v.get('rental_uid')!=row['rental_uid'] or v.get('product_id') not in (None,row['plan']['product_id']):raise ApiError(code='invalid_response')
            if v.get('state') in ('queued','checking'):return None
            if v.get('state')!='ready' or v.get('refunded') is not False:raise ApiError(code='delivery_failed')
        if not active_rental(client,row):raise ApiError(code='rental_inactive')
        a=client.credentials(row['rental_uid'])
    else:
        v=client.offline_account(row['issue_id'],row['buyer_ref']);a=v.get('account')
        if v.get('buyer_ref')!=row['buyer_ref'] or not isinstance(a,dict) or a.get('buyer_ref')!=row['buyer_ref'] or a.get('product_id')!=row['plan']['product_id'] or a.get('id')!=row['issue_id']:raise ApiError(code='invalid_scope')
    login=a.get('steam_login');password=a.get('steam_password')
    if not all(isinstance(s,str) and 1<=len(s)<=256 and not any(c in s for c in '\n\r\x00') for s in (login,password)):raise ApiError(code='invalid_response')
    return login,password

def process(bot,did,row,cfg):
    if row['status'] not in PENDING or row.get('next_at',0)>time.time():return
    try:
        if not fresh(bot,did,row,ACCESS if row['status']=='FINISHING' else PAID):return
        if not ACTIVE.is_set():return
        c,b=client_for(cfg,row)
        if row['status']=='READY':
            latest=binding(store.config(),row['item_id'])
            if latest!=row['plan'] or not latest.get('enabled') or conflict(row['item_id']):return fail(did,'Привязка изменена или отключена')
            preflight(c,b,row)
            if not fresh(bot,did,row) or not ACTIVE.is_set():return
            with store.LOCK:
                if binding(store.config(),row['item_id'])!=row['plan']:return fail(did,'Привязка изменена или отключена')
                if not state(did,status='ATTEMPTING',attempts=0):return
            row=store.orders()[did]
        if row['status']=='ATTEMPTING':
            # Same persisted key/body for every retry. Never buy a replacement automatically.
            if row['attempts']>=3:return fail(did,'Неясный результат покупки; проверьте KoSell','UNCERTAIN')
            if not fresh(bot,did,row) or not ACTIVE.is_set():return
            if not state(did,attempts=row['attempts']+1,next_at=time.time()+30):return
            row=store.orders()[did]
            try:result=submit(c,row)
            except ApiError as exc:
                if exc.status in (429,503) or exc.code in ('network','invalid_response'):
                    state(did,next_at=time.time()+max(30,exc.retry_after));return
                return fail(did,'Покупка не подтверждена: '+exc.code,'UNCERTAIN')
            if not state(did,status='PREPARING',next_at=0,**result):notify(f'KoSell: покупка по возвращённой сделке {did}; проверьте вручную');return
            row=store.orders()[did]
        if row['status']=='PREPARING':
            if time.time()-row['created_at']>7200:return fail(did,'Истёк срок проверки выдачи','UNCERTAIN')
            credentials=delivery_credentials(c,row)
            if not credentials:state(did,next_at=time.time()+10);return
            if not fresh(bot,did,row) or not ACTIVE.is_set():return
            if not state(did,status='SENDING'):return
            if not ACTIVE.is_set() or store.orders().get(did,{}).get('status')!='SENDING':return
            mode='Аренда Steam' if row['plan']['kind']=='rental' else 'Оффлайн-аккаунт Steam (доступ без передачи владения)'
            expires=f'\nДо: {row["expires_at"]}' if row['plan']['kind']=='rental' else '\nИспользуйте только оффлайн-режим. Не меняйте пароль и данные аккаунта.'
            text=f'KoSell: защищённая выдача\n{mode}\nЛогин: {credentials[0]}\nПароль: {credentials[1]}{expires}\nЕсли нужен Steam Guard, напишите: код {row["public_ref"]}'
            try:sent=bot.account.send_message(chat_id=row['chat_id'],text=text)
            except Exception:return fail(did,'Неясная отправка данных покупателю; проверьте чат','UNCERTAIN')
            if not objid(sent):return fail(did,'Неясная отправка данных покупателю; проверьте чат','UNCERTAIN')
            if not state(did,status='FINISHING',message_id=objid(sent)):return
            row=store.orders()[did]
        if row['status']=='FINISHING':
            d=fresh(bot,did,row,ACCESS)
            if not d:return
            if cfg.get('auto_complete') is True and d.status in PAID:
                if not ACTIVE.is_set() or not state(did,status='MARKING'):return
                try:v=bot.account.update_deal(did,ItemDealStatuses.SENT)
                except Exception:return fail(did,'Данные выданы; проверьте статус сделки','UNCERTAIN')
                if getattr(v,'status',None)!=ItemDealStatuses.SENT:return fail(did,'Данные выданы; проверьте статус сделки','UNCERTAIN')
            state(did,status='DONE');notify(f'KoSell: выдан заказ {did}')
    except ApiError as exc:
        if row['status']=='PREPARING' and (exc.status in (429,503) or exc.code=='network'):
            state(did,next_at=time.time()+max(30,exc.retry_after));return
        fail(did,'Проверка KoSell: '+exc.code,'UNCERTAIN' if row['status']!='READY' else 'MANUAL')
    except Exception:
        fail(did,'Не удалось подтвердить операцию','UNCERTAIN' if row['status']!='READY' else 'MANUAL')

def tick(bot):
    if not ACTIVE.is_set() or not TICK.acquire(blocking=False):return
    try:
        cfg=store.config()
        for did,row in store.orders().items():
            if not ACTIVE.is_set():return
            if row.get('status') in PENDING:process(bot,did,row,cfg)
    finally:TICK.release()

async def on_message(bot,event):
    """Only a buyer already issued provider access can request its own Guard code."""
    if not ACTIVE.is_set() or not official(bot):return
    m=re.fullmatch(r'код\s+([0-9a-f]{12})',str(getattr(event.message,'text','') or '').strip(),re.I)
    if not m:return
    buyer=objid(getattr(event.message,'user',None));chat=objid(event.chat)
    matches=[(k,v) for k,v in store.orders().items() if v.get('public_ref')==m[1].lower() and v.get('buyer_id')==buyer and v.get('chat_id')==chat and v.get('status')=='DONE']
    if len(matches)!=1:return
    did,row=matches[0]
    await asyncio.to_thread(guard,bot,did,row)

def guard(bot,did,row):
    if not TICK.acquire(blocking=False):return
    try:
        if not ACTIVE.is_set() or not fresh(bot,did,row,ACCESS):return
        current=store.orders()[did]
        if current.get('status')!='DONE' or current.get('guard_uncertain') or current.get('guard_next',0)>time.time():return
        client,_=client_for(store.config(),row)
        if row['plan']['kind']=='rental':
            if not active_rental(client,row):return
        else:
            rules=client.guard_rules(row['issue_id'],row['buyer_ref'])
            if rules.get('buyer_ref')!=row['buyer_ref'] or rules.get('can_request') is not True:return
        if not fresh(bot,did,row,ACCESS) or not ACTIVE.is_set():return
        key=str(uuid4());state(did,guard_operation=key,guard_uncertain=True,guard_next=time.time()+60)
        if not ACTIVE.is_set() or store.orders().get(did,{}).get('status')!='DONE':return
        try:
            v=client.rental_code(row['rental_uid']) if row['plan']['kind']=='rental' else client.offline_code(row['issue_id'],row['buyer_ref'],key)
        except ApiError as exc:
            # Never consume a second code or slot after ambiguous outcome.
            if exc.status in (400,403,404,409,422,429):state(did,guard_uncertain=False,guard_next=time.time()+max(60,exc.retry_after))
            else:notify(f'KoSell: проверьте код по сделке {did}')
            return
        if row['plan']['kind']=='offline' and v.get('buyer_ref')!=row['buyer_ref']:return
        if row['plan']['kind']=='rental' and v.get('success') is not True:state(did,guard_uncertain=False);return
        code=v.get('code');sec=v.get('expires_in')
        if not isinstance(code,str) or not re.fullmatch(r'[A-Za-z0-9]{4,10}',code):return
        if not fresh(bot,did,row,ACCESS) or not ACTIVE.is_set():return
        # No persisted or logged code; send only to this paid buyer's deal chat.
        try:sent=bot.account.send_message(chat_id=row['chat_id'],text='KoSell: защищённый код\nКод Steam Guard: '+code+(f' (до {sec} сек.)' if type(sec) is int and sec>0 else ''))
        except Exception:return notify(f'KoSell: проверьте отправку кода по сделке {did}')
        if objid(sent):state(did,guard_uncertain=False)
    except Exception:notify(f'KoSell: код не подтверждён для сделки {did}')
    finally:TICK.release()

async def start(module):
    global thread
    with RUN:
        if not supported():
            ACTIVE.clear();STOP.set();notify('KoSell: обновите Vortix-Flow до версии с маскировкой сообщений. Автовыдача отключена.');return
        ACTIVE.set();STOP.clear()
        if thread and thread.is_alive():return
        for did,row in store.orders().items():
            if row.get('status') in ('SENDING','MARKING'):fail(did,'Прерванная отправка; проверьте вручную','UNCERTAIN')
        def run():
            while not STOP.wait(5):
                try:
                    bot=get_playerok_bot()
                    if bot and official(bot):tick(bot)
                except Exception:log.warning('KoSell: цикл не выполнен')
        thread=Thread(target=run,daemon=True,name='kosell');thread.start()
async def stop(module):ACTIVE.clear();STOP.set()
