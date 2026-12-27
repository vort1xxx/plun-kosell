from pathlib import Path
from threading import RLock
from tempfile import NamedTemporaryFile
from copy import deepcopy
import os,json,secrets,hmac,hashlib

ROOT=Path(__file__).resolve().parent
LOCK=RLock()
DEFAULT={'api_key':'','base':'https://ru.kosell.store/api/v1','owner':None,'role':'','auto_complete':False,'mappings':[]}

def read(path,default):
    with LOCK:
        if not path.exists():return deepcopy(default)
        with path.open(encoding='utf-8-sig') as f:v=json.load(f)
        if not isinstance(v,dict):raise ValueError('Повреждены данные KoSell')
        return v

def write(path,v):
    with LOCK:
        path.parent.mkdir(parents=True,exist_ok=True);tmp=None
        try:
            with NamedTemporaryFile('w',encoding='utf-8',dir=path.parent,delete=False) as f:
                tmp=f.name;json.dump(v,f,ensure_ascii=False,indent=2);f.flush();os.fsync(f.fileno())
            os.replace(tmp,path)
        finally:
            if tmp and os.path.exists(tmp):os.unlink(tmp)

def config():return {**deepcopy(DEFAULT),**read(ROOT/'module_settings/config.json',DEFAULT)}
def save_config(v):write(ROOT/'module_settings/config.json',v)
def orders():return read(ROOT/'module_data/orders.json',{})
def save_orders(v):write(ROOT/'module_data/orders.json',v)
def buyer_ref(seller,buyer):
    # KOSell receives a stable pseudonym; no Playerok login, password or user ID.
    with LOCK:
        path=ROOT/'module_data/scope.json';v=read(path,{})
        if 'secret' not in v:v['secret']=secrets.token_hex(32);write(path,v)
        return 'vortix-'+hmac.new(bytes.fromhex(v['secret']),f'{seller}:{buyer}'.encode(),hashlib.sha256).hexdigest()
