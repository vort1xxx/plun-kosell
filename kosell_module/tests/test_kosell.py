"""Offline contract, paid-event and menu tests. No real API key or paid calls."""
import asyncio,hashlib,importlib.util,json,os,sys,tempfile,unittest,zipfile
from datetime import datetime,timedelta,timezone
from pathlib import Path
from types import ModuleType,SimpleNamespace as N
from unittest.mock import Mock,patch
from uuid import uuid4
from decimal import Decimal
from aiogram import Bot,Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.methods import AnswerCallbackQuery,SendMessage,EditMessageText,DeleteMessage
from aiogram.types import CallbackQuery,Chat,Message,Update,User,MessageEntity

# Run from a source or imported module, against the actual Flow enum definitions.
ROOT=Path(__file__).resolve().parents[2]
FLOW=Path(os.environ.get('FLOW_SOURCE',ROOT.parent/'flow-short-ui'))

def mod(name,**kw):m=ModuleType(name);m.__dict__.update(kw);sys.modules[name]=m;return m

def load(name,path):
    s=importlib.util.spec_from_file_location(name,path);m=importlib.util.module_from_spec(s);sys.modules[name]=m;s.loader.exec_module(m);return m

with patch.dict(sys.modules,{}):
    mod('playerokapi',__path__=[]);e=load('playerokapi.enums',FLOW/'playerokapi/enums.py')
    mod('plbot',__path__=[]);pl=mod('plbot.playerokbot',get_playerok_bot=lambda:None,KOSELL_CHAT_REDACTION=True);sys.modules['plbot'].playerokbot=pl
    mod('settings',Settings=N(get=lambda key:{'telegram':{'bot':{'signed_users':[1]}}}))
    from aiogram.filters.callback_data import CallbackData
    class MN(CallbackData,prefix='mennav'):to:str
    mod('tgbot',__path__=[],callback_datas=N(MenuNavigation=MN));mod('tgbot.telegrambot',get_telegram_bot=lambda:None,get_telegram_bot_loop=lambda:None)
    mod('core',__path__=[]);mod('core.autobump_groups',__path__=[]);mod('core.autobump_groups.worker',holdboost_configuration=lambda:{})
    mod('kosell_test',__path__=[str(ROOT/'kosell_module')]);a=load('kosell_test.api',ROOT/'kosell_module/api.py');st=load('kosell_test.storage',ROOT/'kosell_module/storage.py');red=load('kosell_test.redaction',ROOT/'kosell_module/redaction.py')
    eng=load('kosell_test.engine',ROOT/'kosell_module/engine.py');menu=load('kosell_test.menu',ROOT/'kosell_module/menu.py')
    # Verify the exact module entry point imports and registers all intended hooks.
    entry=load('kosell_test.__init__',ROOT/'kosell_module/__init__.py')
    # Stubs are restored by patch; keep only runtime imports needed in test functions.
    captured={k:v for k,v in sys.modules.items() if k.startswith(('plbot','core.autobump_groups','modules.steamawards'))}

class ApiTests(unittest.TestCase):
    def setUp(self):self.session=Mock();self.session.request.return_value=N(status_code=200,json=lambda:{},headers={});self.client=a.Client('not-real-key',session=self.session)
    def test_exact_rent_contract(self):
        key=str(uuid4());self.client.rent(4,24,'RUB','12.50',key)
        q=self.session.request.call_args;self.assertEqual(q.args,('POST',a.BASE+'/rental/rent-capped'))
        self.assertEqual(q.kwargs['headers']['Idempotency-Key'],key);self.assertEqual(q.kwargs['headers']['X-API-Key'],'not-real-key');self.assertFalse(q.kwargs['allow_redirects']);self.assertEqual(q.kwargs['json'],{'product_id':4,'duration_hours':24,'currency':'RUB','max_price':'12.50','verify_before_issue':True})
    def test_offline_exact_scope(self):
        key=str(uuid4());self.client.issue(4,'vortix-test',key);q=self.session.request.call_args
        self.assertEqual(q.args[1],a.BASE+'/offline/games/4/issue');self.assertEqual(q.kwargs['params'],{'buyer_ref':'vortix-test'});self.assertIsNone(q.kwargs['json']);self.assertEqual(q.kwargs['headers']['Idempotency-Key'],key)
    def test_invalid_key_scope_or_host(self):
        for host in ('https://evil.test','http://ru.kosell.store/api/v1'):
            with self.assertRaises(a.ApiError):a.Client('key',host)
        with self.assertRaises(a.ApiError):self.client.issue(1,'https://evil.test',str(uuid4()))
        with self.assertRaises(a.ApiError):self.client.credentials('../../other')
        self.session.request.assert_not_called()
    def test_redirect_is_rejected(self):
        self.session.request.return_value=N(status_code=302,json=lambda:{},headers={})
        with self.assertRaises(a.ApiError):self.client.balance()
        self.assertEqual(self.session.request.call_count,1)
    def test_error_never_leaks_response(self):
        self.session.request.return_value=N(status_code=429,json=lambda:{'detail':{'code':'SECRET'}},headers={'Retry-After':'60'})
        with self.assertRaises(a.ApiError) as cm:self.client.balance()
        self.assertNotIn('SECRET',str(cm.exception));self.assertEqual(cm.exception.retry_after,60)
    def test_four_decimal_cap(self):
        with self.assertRaises(a.ApiError):self.client.rent(1,1,'USD','1.00001',str(uuid4()))
        self.session.request.assert_not_called()

class EngineTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.addCleanup(patch.stopall)
        patch.object(st,'ROOT',Path(self.temp.name)).start();patch.object(eng,'supported',return_value=True).start();patch.object(eng,'conflict',return_value=False).start();patch.object(eng,'notify').start()
        eng.ACTIVE.set();self.addCleanup(eng.ACTIVE.clear)
        self.item=N(id='item',name='Steam rental',user=N(id='seller'),status=e.ItemStatuses.APPROVED,obtaining_type=N(name='Аренда'),category=N(name='Аккаунты'))
        self.deal=N(id='deal',user=N(id='buyer'),chat=N(id='chat'),item=self.item,direction=e.ItemDealDirections.OUT,status=e.ItemDealStatuses.PAID,has_problem=False)
        self.bot=N(account=Mock(id='seller',api_key='plk_mock'));self.bot.account.get_deal.return_value=self.deal;self.bot.account.get_item.return_value=self.item;self.bot.account.send_message.return_value=N(id='message');self.bot.account.update_deal.return_value=N(status=e.ItemDealStatuses.SENT)
        self.plan={'key':'a'*12,'kind':'rental','item_id':'item','item_name':'Steam rental','enabled':True,'product_id':1,'product_name':'Game','currency':'RUB','hours':1,'cap':'20'}
        self.cfg={**st.DEFAULT,'owner':1,'role':'reseller','api_key':'fake','mappings':[self.plan],'auto_complete':True};st.save_config(self.cfg)
        self.client=Mock();self.balance={'role':'reseller','user_id':1,'balance_rub':100,'balance_usd':1};patch.object(eng,'client_for',return_value=(self.client,self.balance)).start()
        self.client.rental_product.return_value={'available_accounts':1,'min_hours':1,'max_hours':24};self.client.rental_quote.return_value=Decimal('12');self.expires=(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat()
        self.client.rent.return_value={'rental_uid':'rental-x','product_id':1,'duration_hours':1,'currency_used':'RUB','price_rub':12,'expires_at':self.expires,'delivery':{'state':'queued'}}
        self.client.delivery.return_value={'rental_uid':'rental-x','product_id':1,'state':'ready','refunded':False}
        self.client.active_rentals.return_value=[{'rental_uid':'rental-x','product_id':1,'duration_hours':1,'expires_at':self.expires,'time_remaining_seconds':3500}]
        self.client.credentials.return_value={'steam_login':'provider-login','steam_password':'provider-password'}
    def new(self):asyncio.run(eng.on_new_deal(self.bot,N(deal=self.deal,chat=self.deal.chat)))
    def tick(self):eng.tick(self.bot)
    def row(self):return st.orders()['deal']
    def test_paid_rental_full_flow_and_duplicate_event(self):
        self.new();self.new();self.tick();self.tick();self.assertEqual(self.client.rent.call_count,1);self.assertEqual(self.row()['status'],'DONE');self.bot.account.update_deal.assert_called_once_with('deal',e.ItemDealStatuses.SENT)
        self.assertEqual(self.bot.account.send_message.call_args.kwargs['chat_id'],'chat');self.assertIn('provider-password',self.bot.account.send_message.call_args.kwargs['text']);self.assertNotIn('provider-password',json.dumps(st.orders()));self.assertNotIn('provider-login',json.dumps(st.orders()))
    def test_wait_for_provider_ready(self):
        self.client.delivery.return_value={'rental_uid':'rental-x','product_id':1,'state':'checking','refunded':False};self.new();self.tick();self.assertEqual(self.row()['status'],'PREPARING');self.client.credentials.assert_not_called();self.bot.account.send_message.assert_not_called()
    def test_cost_cap_and_balance(self):
        self.client.rental_quote.return_value=Decimal('21');self.new();self.tick();self.assertEqual(self.row()['status'],'MANUAL');self.client.rent.assert_not_called()
    def test_purchase_uses_same_durable_key(self):
        self.client.rent.side_effect=[a.ApiError(code='network'),self.client.rent.return_value];self.new();self.tick();self.assertEqual(self.row()['status'],'ATTEMPTING');eng.state('deal',next_at=0);self.tick();self.assertEqual(self.client.rent.call_count,2);self.assertEqual(self.client.rent.call_args_list[0],self.client.rent.call_args_list[1]);self.assertEqual(self.row()['status'],'DONE')
    def test_rollback_prevents_supplier_spend(self):
        self.new();self.deal.status=e.ItemDealStatuses.ROLLED_BACK;self.tick();self.assertEqual(self.row()['status'],'ROLLED_BACK');self.client.rent.assert_not_called()
    def test_sending_failure_never_rebuys(self):
        self.bot.account.send_message.side_effect=RuntimeError('sensitive');self.new();self.tick();self.assertEqual(self.row()['status'],'UNCERTAIN');self.tick();self.client.rent.assert_called_once();self.bot.account.update_deal.assert_not_called()
    def test_wrong_recipient_is_rejected(self):
        self.new();self.deal.chat=N(id='other');self.tick();self.client.rent.assert_not_called();self.bot.account.send_message.assert_not_called()
    def test_incoming_deal_or_foreign_listing_not_a_sale(self):
        self.deal.direction=e.ItemDealDirections.IN;self.new();self.assertFalse(st.orders());self.deal.direction=e.ItemDealDirections.OUT;self.item.user=N(id='other');self.new();self.assertFalse(st.orders())
    def test_disabled_mapping_remains_skipped(self):
        self.plan['enabled']=False;st.save_config(self.cfg);self.new();self.plan['enabled']=True;st.save_config(self.cfg);self.new();self.tick();self.assertEqual(self.row()['status'],'SKIPPED_DISABLED');self.client.rent.assert_not_called()
    def test_core_redaction_required(self):
        eng.supported.return_value=False;self.new();self.assertFalse(st.orders())
    def setup_offline(self):
        self.item.obtaining_type=N(name='Оффлайн-аккаунт');self.plan['kind']='offline';st.save_config(self.cfg);self.client.subscription.return_value={'active':True};self.client.offline_catalog.return_value=[{'id':1,'available':True,'is_denuvo':True,'received':False}]
        self.new();r=self.row();scope=r['buyer_ref'];self.assertNotIn('buyer',scope)
        account={'buyer_ref':scope,'id':9,'product_id':1,'steam_login':'provider-offline','steam_password':'provider-password'}
        self.client.attempt.return_value={'buyer_ref':scope,'committed':True,'account':account,'attempt':{'buyer_ref':scope,'product_id':1,'issue_id':9,'kind':'issue','idempotency_key':r['operation']}}
        self.client.offline_account.return_value={'buyer_ref':scope,'account':account};return scope
    def test_offline_reseller_purchase(self):
        scope=self.setup_offline();self.tick();self.assertEqual(self.row()['status'],'DONE');self.client.issue.assert_called_once_with(1,scope,self.row()['operation']);self.client.rent.assert_not_called();self.assertNotIn('provider-password',json.dumps(st.orders()))
    def test_offline_scope_mismatch_stops_delivery(self):
        self.setup_offline();self.client.attempt.return_value['buyer_ref']='other';self.tick();self.assertEqual(self.row()['status'],'UNCERTAIN');self.bot.account.send_message.assert_not_called()
    def test_offline_no_subscription_no_purchase(self):
        self.setup_offline();self.client.subscription.return_value={'active':False};self.tick();self.client.issue.assert_not_called();self.assertEqual(self.row()['status'],'MANUAL')
    def test_guard_scope_and_explicit_request(self):
        self.new();self.tick();self.client.rental_code.return_value={'success':True,'code':'X8F42','expires_in':20};r=self.row()
        asyncio.run(eng.on_message(self.bot,N(message=N(text='код '+r['public_ref'],user=N(id='stranger')),chat=N(id='chat'))));self.client.rental_code.assert_not_called()
        asyncio.run(eng.on_message(self.bot,N(message=N(text='код '+r['public_ref'],user=N(id='buyer')),chat=N(id='chat'))));self.client.rental_code.assert_called_once();self.assertNotIn('X8F42',json.dumps(st.orders()))
    def test_failed_delivery_never_gets_credentials(self):
        self.client.delivery.return_value={'rental_uid':'rental-x','product_id':1,'state':'failed','refunded':True};self.new();self.tick();self.client.credentials.assert_not_called();self.bot.account.send_message.assert_not_called()

class Session(BaseSession):
    def __init__(self):super().__init__();self.calls=[]
    async def close(self):pass
    async def make_request(self,bot,method,timeout=None):
        self.calls.append(method)
        if isinstance(method,(AnswerCallbackQuery,DeleteMessage)):return True
        return Message(message_id=getattr(method,'message_id',None) or 100,date=1,chat=Chat(id=1,type='private'),from_user=User(id=bot.id,first_name='Bot',is_bot=True),text=getattr(method,'text',None),reply_markup=getattr(method,'reply_markup',None))
    async def stream_content(self,*a,**kw):yield b''

class MenuTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.addCleanup(patch.stopall);patch.object(st,'ROOT',Path(self.tmp.name)).start();patch.object(eng,'supported',return_value=True).start()
        self.session=Session();self.bot=Bot(token='123456:fake-token',session=self.session);self.dp=Dispatcher();self.dp.include_router(menu.router)
    async def click(self,data,user=1):
        msg=Message(message_id=100,date=1,chat=Chat(id=1,type='private'),from_user=User(id=self.bot.id,first_name='Bot',is_bot=True))
        q=CallbackQuery(id='qid',from_user=User(id=user,first_name='User',is_bot=False),chat_instance='1',data=data,message=msg)
        await self.dp.feed_update(self.bot,Update(update_id=1,callback_query=q));return self.session.calls[-1]
    async def test_real_router_menu_and_auth(self):
        m=Message(message_id=5,date=1,chat=Chat(id=1,type='private'),from_user=User(id=1,first_name='Admin',is_bot=False),text='/kosell',entities=[MessageEntity(type='bot_command',offset=0,length=7)])
        await self.dp.feed_update(self.bot,Update(update_id=1,message=m));r=self.session.calls[-1];self.assertIsInstance(r,SendMessage);self.assertIn('ko:add',[b.callback_data for row in r.reply_markup.inline_keyboard for b in row]);r=await self.click('ko:auto',user=2);self.assertIsInstance(r,AnswerCallbackQuery);self.assertFalse(st.config()['auto_complete'])
        await self.click('ko:auto');self.assertTrue(st.config()['auto_complete'])

if __name__=='__main__':unittest.main()
