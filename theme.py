"""Shared presentation for MAIN · GIFTS Telegram messages."""
import html
import json
from pathlib import Path

ICONS = {}
if Path('emoji.json').exists():
    for item in json.loads(Path('emoji.json').read_text()):
        ICONS.setdefault(item['emoji'], item['id'])


def icon(emoji):
    value = ICONS.get(emoji)
    return f'<tg-emoji emoji-id="{value}">{emoji}</tg-emoji>' if value else emoji


def heading(section, emoji=None):
    prefix = icon(emoji)+' ' if emoji else ''
    return f'{prefix}<b>MAIN · GIFTS</b>\n<b>{html.escape(section)}</b>\n\n'


def button(text, callback=None, url=None, emoji=None):
    result = {'text':text}
    if callback:result['callback_data']=callback
    if url:result['url']=url
    if emoji and emoji in ICONS:result['icon_custom_emoji_id']=ICONS[emoji]
    return result


def back_row():
    return [button('Главное меню',callback='access:home')]
