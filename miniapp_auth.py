import hashlib
import hmac
import json
import time
from urllib.parse import parse_qsl


def validate_init_data(raw, token, max_age=86400, now=None):
    if not isinstance(raw,str) or not raw or len(raw)>16384:
        raise ValueError('Открой приложение через Telegram')
    pairs=parse_qsl(raw,keep_blank_values=True,strict_parsing=True)
    values=dict(pairs)
    if len(values)!=len(pairs):raise ValueError('Некорректная авторизация Telegram')
    provided=values.pop('hash','')
    check='\n'.join(f'{key}={value}' for key,value in sorted(values.items()))
    secret=hmac.new(b'WebAppData',token.encode(),hashlib.sha256).digest()
    expected=hmac.new(secret,check.encode(),hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected,provided):raise ValueError('Подпись Telegram не прошла проверку')
    current=time.time() if now is None else now
    issued=int(values.get('auth_date','0'))
    if issued>current+60 or current-issued>max_age:raise ValueError('Открой Mini App заново: вход устарел')
    user=json.loads(values.get('user','{}'))
    if not isinstance(user,dict) or not isinstance(user.get('id'),int) or isinstance(user['id'],bool) or user['id']<=0:
        raise ValueError('Не удалось подтвердить Telegram аккаунт')
    return user, values.get('start_param','')
