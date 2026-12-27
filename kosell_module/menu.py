"""Compact private Telegram administrator menu."""
import asyncio,re,secrets
from decimal import Decimal
from urllib.parse import urlsplit
from uuid import uuid4
from aiogram import F,Router,types
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State,StatesGroup
from aiogram.types import InlineKeyboardMarkup,InlineKeyboardButton
from settings import Settings as MainSettings
from plbot.playerokbot import get_playerok_bot
from tgbot import callback_datas as calls
from . import storage as store,engine
from .api import Client,ApiError,money

router=Router()
class Setup(StatesGroup):input=State()


def authorized(user,chat):
    cfg=MainSettings.get('config') or {}
    return user and str(user.id) in {str(x) for x in cfg.get('telegram',{}).get('bot',{}).get('signed_users',[])} and getattr(chat,'type',None)=='private'

def btn(t,d):return InlineKeyboardButton(text=t,callback_data='ko:'+d)
def keyboard(rows):return InlineKeyboardMarkup(inline_keyboard=rows)
def back(d='menu'):return [[btn('⬅️ Назад',d)]]

def render(c):
    return 'KoSell\nAPI-ключ: '+('задан' if c['api_key'] else 'не задан')+('' if engine.supported() else '\nОбновите Vortix-Flow: автовыдача отключена.'),keyboard([[btn('➕ Привязать товар','add')],[btn('📋 Привязки','list:0')],[btn('🔑 API-ключ','key'),btn('💰 Баланс','balance')],[btn('Подписка оффлайн','subscription')],[btn('Сделки','orders')],[btn('Авто-выполнение: '+('вкл' if c['auto_complete'] else 'выкл'),'auto')],[InlineKeyboardButton(text='🏠 Главное меню',callback_data=calls.MenuNavigation(to='default').pack())]])

async def edit(msg,text,markup):
    try:await msg.edit_text(text,reply_markup=markup,parse_mode=None)
    except Exception:
        # Do not log any callback text; edit failures leave the original unchanged.
        pass

async def show(msg):
    t,k=render(store.config());await edit(msg,t,k)

@router.message(Command('kosell'))
async def menu(message:types.Message,state:FSMContext):
    await state.clear()
    if not authorized(message.from_user,message.chat):return await message.answer('Доступно авторизованным администраторам в личном чате.')
    t,k=render(store.config());await message.answer(t,reply_markup=k,parse_mode=None)

async def prompt(callback,state,field,text,**data):
    await state.clear();await state.set_state(Setup.input)
    await state.update_data(field=field,chat=callback.message.chat.id,message=callback.message.message_id,user=callback.from_user.id,nonce=secrets.token_hex(4),**data)
    await edit(callback.message,text,keyboard(back()))

async def wizard(message,state,text,rows):
    data=await state.get_data()
    await message.bot.edit_message_text(chat_id=data['chat'],message_id=data['message'],text=text,reply_markup=keyboard(rows),parse_mode=None)


def row_by_id(c,key):
    r=[x for x in c['mappings'] if x.get('key')==key]
    return r[0] if len(r)==1 else None

def revision(row):
    import hashlib,json
    return hashlib.sha256(json.dumps(row,sort_keys=True,ensure_ascii=False).encode()).hexdigest()[:8]


def detail(row):
    mode='Аренда' if row['kind']=='rental' else 'Оффлайн'
    data=f"{row['item_name']}\n{mode}: {row['product_name']}"
    if row['kind']=='rental':data+=f"\n{row['hours']} ч.\nЛимит {row['cap']} {row['currency']}"
    data+='\n'+('Включено' if row['enabled'] else 'Отключено')
    key=row['key'];rev=revision(row);rows=[[btn('Изменить','change:'+key+':'+rev)],[btn('Отключить' if row['enabled'] else 'Включить','toggle:'+key+':'+rev)],[btn('Удалить','delete:'+key+':'+rev)]]+back('list:0')
    return data,keyboard(rows)

async def show_list(msg,page):
    c=store.config();r=c['mappings'];pages=max(1,(len(r)+7)//8);page=max(0,min(page,pages-1))
    rows=[[btn(('🟢 ' if x['enabled'] else '⏸ ')+x['item_name'][:10],'open:'+x['key'])] for x in r[page*8:page*8+8]]
    nav=[]
    if page:nav.append(btn('◀','list:'+str(page-1)))
    if page+1<pages:nav.append(btn('▶','list:'+str(page+1)))
    if nav:rows.append(nav)
    await edit(msg,f'Привязки {page+1}/{pages}',keyboard(rows+back()))


def provider_account(c):
    v=engine.client_for(c)[1];return v

async def find_item(value):
    raw=value.strip();bot=get_playerok_bot()
    if not bot or not engine.official(bot):raise ValueError('Нужен официальный API Playerok.')
    slug=None
    if raw.startswith('https://'):
        u=urlsplit(raw)
        if u.netloc not in ('playerok.com','www.playerok.com') or u.fragment or u.query or not u.path.startswith('/products/') or len(u.path.strip('/').split('/'))!=2:raise ValueError('Нужна ссылка на товар Playerok.')
        slug=u.path.strip('/').split('/')[-1];raw=slug
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,250}',raw):raise ValueError('Нужна ссылка или ID товара.')
    def run():
        try:return bot.account.get_item(slug=slug) if slug else bot.account.get_item(id=raw)
        except Exception:return None
    item=await asyncio.to_thread(run)
    if not item or not engine.owned(item,bot.account):raise ValueError('Товар должен быть опубликован и принадлежать вашему магазину.')
    if engine.conflict(str(item.id)):raise ValueError('Товар уже связан с другим модулем.')
    return item,bot

async def ask_game(msg,state,kind,data):
    data=dict(data,kind=kind);await state.set_state(Setup.input);await state.update_data(field='game',**{k:v for k,v in data.items() if k!='field'})
    await edit(msg,'Введите ID игры или часть названия в KoSell.',keyboard(back()))

async def save_row(message,state,data,cap=None):
    cfg=store.config();bot=get_playerok_bot()
    def verify():
        if not bot or not engine.official(bot):raise ValueError('Нужен официальный API Playerok.')
        item=bot.account.get_item(id=data['item_id'])
        if not engine.owned(item,bot.account) or not engine.expected_mode(item,data['kind']):raise ValueError('Товар неактивен или способ передачи не совпадает.')
        if engine.conflict(data['item_id']):raise ValueError('Товар уже связан с другим модулем.')
        client,balance=engine.client_for(cfg)
        if data['kind']=='offline' and balance['role'].lower() not in engine.RESELLER:raise ValueError('KoSell: необходим доступ реселлера.')
        if data['kind']=='rental':
            value=client.rental_quote(data['product_id'],data['hours'],data['currency'])
            if value>money(cap,True):raise ValueError('Цена выше лимита.')
        return item
    item=await asyncio.to_thread(verify)
    row={'key':data.get('edit_key') or uuid4().hex[:12],'item_id':str(item.id),'item_name':item.name,'kind':data['kind'],'product_id':data['product_id'],'product_name':data['product_name'],'enabled':False}
    if data['kind']=='rental':row.update(hours=data['hours'],currency=data['currency'],cap=str(cap))
    with store.LOCK:
        latest=store.config()
        if latest.get('owner')!=cfg.get('owner') or latest.get('base')!=cfg.get('base'):raise ValueError('API-ключ изменился, начните заново.')
        existing=engine.binding(latest,row['item_id'])
        if data.get('edit_key'):
            if not existing or existing['key']!=data['edit_key'] or revision(existing)!=data['edit_rev']:raise ValueError('Привязка изменилась, начните заново.')
            latest['mappings']=[x for x in latest['mappings'] if x['key']!=existing['key']]
        elif existing:raise ValueError('Товар уже привязан.')
        latest['mappings'].append(row);store.save_config(latest)
    t,k=detail(row)
    await message.bot.edit_message_text(chat_id=data['chat'],message_id=data['message'],text='Сохранено. Включите привязку после проверки.\n\n'+t,reply_markup=k,parse_mode=None);await state.clear()

@router.callback_query(F.data.startswith('ko:'))
async def callback(c:types.CallbackQuery,state:FSMContext):
    if not c.message or not authorized(c.from_user,c.message.chat):return await c.answer('Нет доступа.',show_alert=True)
    await c.answer();parts=c.data.split(':');action=parts[1];cfg=store.config()
    if action=='menu':await state.clear();return await show(c.message)
    if action=='list':await state.clear();return await show_list(c.message,int(parts[2]) if len(parts)>2 and parts[2].isdigit() else 0)
    if action=='key':return await prompt(c,state,'api','Отправьте API-ключ KoSell. Сообщение будет удалено.')
    if action=='balance':
        try:v=await asyncio.to_thread(provider_account,cfg);txt=f"KoSell\n{v['balance_rub']} ₽\n{v['balance_usd']} $\nРоль: {v['role']}"
        except Exception:txt='Не удалось проверить баланс.'
        return await edit(c.message,txt,keyboard(back()))
    if action=='subscription':
        try:
            client,b=await asyncio.to_thread(engine.client_for,cfg);v=await asyncio.to_thread(client.subscription);txt='Оффлайн: '+('подписка активна до '+str(v.get('expires_at')) if v.get('active') is True else 'подписка не активна')+'\nАвтопродление: '+('вкл' if v.get('auto_renew') else 'выкл')
        except Exception:txt='Не удалось проверить подписку.'
        return await edit(c.message,txt,keyboard(back()))
    if action=='auto':
        with store.LOCK:
            cfg=store.config();cfg['auto_complete']=not cfg['auto_complete'];store.save_config(cfg)
        return await show(c.message)
    if action=='orders':
        rows=list(store.orders().items());rows.sort(key=lambda x:x[1].get('created_at',0),reverse=True)
        txt='Сделки\n'+'\n'.join(f"{k}: {v['status']}"+(f" · {v['reason']}" if 'reason' in v else '')+(' · код требует проверки' if v.get('guard_uncertain') else '') for k,v in rows[:12])
        return await edit(c.message,txt,keyboard(back()))
    if action=='add':
        if not cfg['api_key']:return await edit(c.message,'Сначала укажите API-ключ.',keyboard([[btn('API-ключ','key')]]+back()))
        return await prompt(c,state,'item','Пришлите ссылку или ID опубликованного товара Playerok.')
    if action in ('open','change','toggle','delete','confirm_delete') and len(parts)>=3:
        row=row_by_id(cfg,parts[2])
        if not row:return await show_list(c.message,0)
        if action=='open':await state.clear();t,k=detail(row);return await edit(c.message,t,k)
        if len(parts)!=4 or parts[3]!=revision(row):return await edit(c.message,'Привязка изменилась. Откройте заново.',keyboard(back('list:0')))
        if action=='change':
            await prompt(c,state,'game','Введите ID игры или часть названия в KoSell.',kind=row['kind'],item_id=row['item_id'],edit_key=row['key'],edit_rev=revision(row));return
        if action=='delete':return await edit(c.message,'Удалить привязку? Незавершённые сделки сохранятся.',keyboard([[btn('Да, удалить','confirm_delete:'+row['key']+':'+revision(row))]]+back('list:0')))
        with store.LOCK:
            cfg=store.config();current=row_by_id(cfg,row['key'])
            if current!=row:return
            if action=='toggle':current['enabled']=not current['enabled']
            else:cfg['mappings']=[x for x in cfg['mappings'] if x['key']!=row['key']]
            store.save_config(cfg)
        if action=='toggle':t,k=detail(current);return await edit(c.message,t,k)
        return await show_list(c.message,0)
    data=await state.get_data()
    if any((data.get('user')!=c.from_user.id,data.get('chat')!=c.message.chat.id,data.get('message')!=c.message.message_id)):return
    if action=='kind' and len(parts)==4 and parts[3]==data.get('nonce') and parts[2] in ('rental','offline') and data.get('field')=='kind':
        return await ask_game(c.message,state,parts[2],data)
    if action=='game' and len(parts)==4 and parts[3]==data.get('nonce') and data.get('field')=='select_game':
        game=next((x for x in data.get('games',[]) if str(x['id'])==parts[2]),None)
        if not game:return
        await state.update_data(product_id=game['id'],product_name=game['name'])
        if data['kind']=='offline':
            try:return await save_row(c.message,state,await state.get_data())
            except Exception:return await edit(c.message,'Не удалось сохранить привязку.',keyboard(back()))
        await state.update_data(field='hours',min_hours=game['min_hours'],max_hours=game['max_hours']);return await edit(c.message,f"Введите часы ({game['min_hours']}–{game['max_hours']}).",keyboard(back()))
    if action=='currency' and len(parts)==4 and parts[3]==data.get('nonce') and data.get('field')=='currency' and parts[2] in ('RUB','USD'):
        await state.update_data(currency=parts[2],field='cap')
        try:
            client,_=await asyncio.to_thread(engine.client_for,cfg);price=await asyncio.to_thread(client.rental_quote,data['product_id'],data['hours'],parts[2]);txt=f'Текущая закупка {price} {parts[2]}. Введите максимальную цену закупки.'
        except Exception:txt='Цена недоступна. Введите максимальную цену закупки; она будет проверена перед сохранением.'
        return await edit(c.message,txt,keyboard(back()))

@router.message(Setup.input,F.text)
async def input_value(message:types.Message,state:FSMContext):
    if not authorized(message.from_user,message.chat):return
    d=await state.get_data();field=d.get('field');raw=message.text.strip()
    if d.get('chat')!=message.chat.id or d.get('user')!=message.from_user.id:return
    if field=='api':
        removed=True
        try:await message.delete()
        except Exception:removed=False
        try:
            cfg=store.config();client=Client(raw,cfg['base']);v=await asyncio.to_thread(client.balance)
            with store.LOCK:
                cfg=store.config()
                if cfg.get('owner') not in (None,v['user_id']) and (cfg['mappings'] or store.orders()):raise ValueError('Нельзя сменить владельца KoSell при сохранённых заказах.')
                cfg.update(api_key=raw,owner=v['user_id'],role=v['role']);store.save_config(cfg)
            await wizard(message,state,'API-ключ проверен и сохранён.'+('' if removed else '\nУдалите сообщение с ключом вручную.'),back());await state.clear()
        except Exception:await wizard(message,state,'Ключ не подтверждён. Попробуйте снова.',back())
        return
    try:
        if field=='item':
            item,bot=await find_item(raw);iid=str(item.id)
            if engine.binding(store.config(),iid):raise ValueError('Товар уже привязан.')
            modes=[k for k in ('rental','offline') if engine.expected_mode(item,k)]
            if len(modes)!=1:raise ValueError('Нужна категория аренды или оффлайн-аккаунтов.')
            await state.update_data(item_id=iid,field='kind');await wizard(message,state,'Выберите тип выдачи.',[[btn('Аренда' if k=='rental' else 'Оффлайн','kind:'+k+':'+d['nonce'])] for k in modes]+back());return
        if field=='game':
            cfg=store.config();client,b=await asyncio.to_thread(engine.client_for,cfg)
            if d['kind']=='rental':games=await asyncio.to_thread(client.products,'RUB',None if raw.isdigit() else raw)
            else:
                if b['role'].lower() not in engine.RESELLER:raise ValueError('KoSell: необходим доступ реселлера.')
                buyer=store.buyer_ref('admin-preview',str(message.from_user.id));games=await asyncio.to_thread(client.offline_catalog,buyer)
            games=[g for g in games if isinstance(g,dict) and type(g.get('id')) is int and isinstance(g.get('name'),str) and (str(g['id'])==raw if raw.isdigit() else raw.casefold() in g['name'].casefold())][:12]
            if not games:raise ValueError('Игры не найдены.')
            vals=[{k:g[k] for k in ('id','name','min_hours','max_hours') if k in g} for g in games];await state.update_data(games=vals,field='select_game')
            return await wizard(message,state,'Выберите игру.',[[btn(g['name'][:32],'game:'+str(g['id'])+':'+d['nonce'])] for g in vals]+back())
        if field=='hours':
            hours=int(raw)
            if not d['min_hours']<=hours<=d['max_hours']:raise ValueError('Неверный срок.')
            await state.update_data(hours=hours,field='currency');return await wizard(message,state,'Валюта закупки.',[[btn('RUB','currency:RUB:'+d['nonce']),btn('USD','currency:USD:'+d['nonce'])]]+back())
        if field=='cap':
            cap=money(raw.replace(',','.'),True)
            if cap.as_tuple().exponent < -4:raise ValueError('До 4 знаков после запятой.')
            return await save_row(message,state,d,cap)
    except (ValueError,ApiError,KeyError,TypeError):return await wizard(message,state,'Не удалось проверить данные. Повторите ввод.',back())
    except Exception:return await wizard(message,state,'Ошибка проверки. Повторите ввод.',back())
