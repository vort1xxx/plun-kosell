"""KOSell API 1.1.0, documented reseller endpoints only."""
from decimal import Decimal, InvalidOperation
import re
from urllib.parse import quote
from uuid import UUID
import requests

BASE='https://ru.kosell.store/api/v1'
ALLOWED_BASES={BASE,'https://www.kosell.store/api/v1'}
REF=re.compile(r'[A-Za-z0-9._:-]{1,128}\Z')
UID=re.compile(r'[A-Za-z0-9._:-]{1,128}\Z')

class ApiError(Exception):
    def __init__(self,status=0,code='unknown',retry_after=0):
        self.status=status;self.code=code;self.retry_after=retry_after
        super().__init__(f'KOSell API: {status or "network"} ({code})')

SAFE_CODES={'price_changed','insufficient_balance','account_already_issued','account_unavailable','account_replaced','idempotency_conflict','idempotency_key_conflict','attempt_changed','lookup_required','buyer_ref_conflict','no_accounts','no_slots','subscription_required','code_cooldown','code_limit','guard_code_expired','rental_inactive','rental_not_found','api_key_required','invalid_api_key','rental_unavailable','rockstar_code_unavailable','code_cooldown'}

def integer(v):
    if type(v) is not int or v<1:raise ApiError(code='invalid_response')
    return v

def money(v,positive=False):
    if isinstance(v,bool) or not isinstance(v,(str,int,float,Decimal)):raise ApiError(code='invalid_response')
    try:d=Decimal(str(v))
    except InvalidOperation:raise ApiError(code='invalid_response') from None
    if not d.is_finite() or d<0 or (positive and d<=0):raise ApiError(code='invalid_response')
    return d

def uid(v):
    if not isinstance(v,str) or not UID.fullmatch(v):raise ApiError(code='invalid_response')
    return quote(v,safe='')

def ref(v):
    if not isinstance(v,str) or not REF.fullmatch(v):raise ApiError(code='invalid_scope')
    return v

def op_key(v):
    try: return str(UUID(v))
    except (ValueError,TypeError,AttributeError): raise ApiError(code='invalid_operation') from None

class Client:
    def __init__(self,key,base=BASE,session=None):
        if base not in ALLOWED_BASES or not isinstance(key,str) or not key or len(key)>512 or any(c.isspace() for c in key):raise ApiError(code='key_required')
        self.key=key;self.base=base;self.session=session or requests.Session()
        if session is None:self.session.trust_env=False
    def _call(self,method,path,*,body=None,params=None,key=None):
        h={'X-API-Key':self.key,'Accept':'application/json'}
        if key:h['Idempotency-Key']=op_key(key)
        try:r=self.session.request(method,self.base+path,headers=h,json=body,params=params,timeout=(5,30),allow_redirects=False)
        except requests.RequestException:raise ApiError(code='network') from None
        if r.status_code!=200:
            try:
                v=r.json();d=v.get('detail') if isinstance(v,dict) else None
                code=(d.get('code') or d.get('error')) if isinstance(d,dict) else d
                if not code and isinstance(v,dict):code=v.get('error')
            except (ValueError,TypeError,AttributeError):code=None
            retry=r.headers.get('Retry-After','0')
            raise ApiError(r.status_code,code if isinstance(code,str) and code in SAFE_CODES else 'http_error',min(3600,int(retry)) if str(retry).isdigit() else 0)
        try:v=r.json()
        except ValueError:raise ApiError(code='invalid_response') from None
        if not isinstance(v,(dict,list)):raise ApiError(code='invalid_response')
        return v
    def balance(self):
        v=self._call('GET','/account/balance');integer(v.get('user_id'));money(v.get('balance_rub'));money(v.get('balance_usd'))
        if not isinstance(v.get('role'),str):raise ApiError(code='invalid_response')
        return v
    def products(self,currency='RUB',search=None):
        if currency not in {'RUB','USD'}:raise ApiError(code='invalid_currency')
        v=self._call('GET','/rental/products',params={'currency':currency,**({'search':search} if search else {})})
        if not isinstance(v,list):raise ApiError(code='invalid_response')
        return v
    def rental_product(self,product,currency):
        return next((v for v in self.products(currency) if isinstance(v,dict) and type(v.get('id')) is int and v['id']==product),None)
    def rental_quote(self,product,hours,currency):
        integer(product);integer(hours)
        v=self._call('POST','/rental/calculate-price',body={'product_id':product,'hours':hours})
        if v.get('product_id')!=product or v.get('hours')!=hours:raise ApiError(code='invalid_response')
        return money(v.get('total_'+currency.lower()),True)
    def rent(self,product,hours,currency,cap,key):
        integer(product);integer(hours);d=money(cap,True)
        if currency not in {'RUB','USD'} or hours>8760 or d.as_tuple().exponent < -4:raise ApiError(code='invalid_request')
        return self._call('POST','/rental/rent-capped',body={'product_id':product,'duration_hours':hours,'currency':currency,'max_price':str(d),'verify_before_issue':True},key=key)
    def delivery(self,rental):return self._call('GET','/rental/delivery/'+uid(rental))
    def active_rentals(self):return self._call('GET','/rental/active')
    def credentials(self,rental):return self._call('GET','/rental/'+uid(rental)+'/credentials')
    def rental_code(self,rental):return self._call('GET','/rental/'+uid(rental)+'/code')
    def subscription(self):return self._call('GET','/offline/subscription')
    def offline_catalog(self,buyer_ref):
        v=self._call('GET','/offline/catalog',params={'buyer_ref':ref(buyer_ref)})
        if v.get('buyer_ref')!=buyer_ref or not isinstance(v.get('games'),list):raise ApiError(code='invalid_scope')
        return v['games']
    def issue(self,product,buyer_ref,key):return self._call('POST',f'/offline/games/{integer(product)}/issue',params={'buyer_ref':ref(buyer_ref)},key=key)
    def attempt(self,buyer_ref,key):return self._call('GET','/offline/issues/attempts/'+op_key(key),params={'buyer_ref':ref(buyer_ref)})
    def offline_account(self,issue,buyer_ref):return self._call('GET',f'/offline/issues/{integer(issue)}',params={'buyer_ref':ref(buyer_ref)})
    def guard_rules(self,issue,buyer_ref):return self._call('GET',f'/offline/issues/{integer(issue)}/guard-rules',params={'buyer_ref':ref(buyer_ref)})
    def offline_code(self,issue,buyer_ref,key):return self._call('POST',f'/offline/issues/{integer(issue)}/guard',params={'buyer_ref':ref(buyer_ref)},key=key)
