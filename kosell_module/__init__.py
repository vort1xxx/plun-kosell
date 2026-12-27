from playerokapi.enums import EventTypes
from .menu import router
from .engine import start,stop,on_new_deal,on_message,rollback
NAME='kosell'
VERSION='1.0.0'
PREFIX='KoSell ·'
DESCRIPTION='Автовыдача аренды Steam и оффлайн-аккаунтов через KOSell API.'
AUTHORS=''
LINKS='https://kosell.store/developers'
MODULE_SETTINGS_COMMAND='kosell'
BOT_EVENT_HANDLERS={'ON_MODULE_ENABLED':[start],'ON_MODULE_DISABLED':[stop]}
PLAYEROK_EVENT_HANDLERS={EventTypes.NEW_DEAL:[on_new_deal],EventTypes.NEW_MESSAGE:[on_message],EventTypes.DEAL_ROLLED_BACK:[rollback]}
TELEGRAM_BOT_ROUTERS=[router]
