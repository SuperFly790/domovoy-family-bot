"""Release-local maintenance, always invoked using the candidate venv."""
from __future__ import annotations
import argparse
import asyncio
import getpass
import json
import os
from pathlib import Path
import sys
from dotenv import dotenv_values
from deploy.common import atomic_bytes


async def initialize():
    from .db import init_db, seed_allowed_users, seed_default_people, backfill_category_keys
    from .categories import seed_categories
    from .notifications import ensure_notification_schema
    await init_db()
    await seed_allowed_users()
    await seed_default_people()
    await seed_categories()
    await backfill_category_keys()
    await ensure_notification_schema()


async def health(network=True):
    from .config import get_settings
    from .db import connection
    from .migrations import SCHEMA_VERSION
    from .ai_providers import get_runtime_provider_name, provider_status
    s = get_settings()
    # Settings validates IDs/timezone; no configuration values go to stdout.
    async with connection() as db:
        row = await (await db.execute('SELECT MAX(version) FROM schema_version')).fetchone()
        if row[0] != SCHEMA_VERSION:
            raise RuntimeError('SCHEMA_MISMATCH')
        check = await (await db.execute('PRAGMA integrity_check')).fetchone()
        if check[0] != 'ok':
            raise RuntimeError('DB_INTEGRITY_FAILED')
    if network:
        from aiogram import Bot
        from aiogram.client.session.aiohttp import AiohttpSession
        bot = Bot(s.bot_token, session=AiohttpSession(proxy=s.telegram_proxy_url or None, timeout=15))
        try:
            await bot.get_me(request_timeout=15)
        finally:
            await bot.session.close()
        result = await provider_status(await get_runtime_provider_name(), live=True)
        if not result.reachable:
            raise RuntimeError('ACTIVE_PROVIDER_UNAVAILABLE')
    print('HEALTH=PASS')


def configure():
    """Hidden token inputs, JSON-quoted dotenv values, validate before replace."""
    from .config import Settings
    target = Path(os.environ['DOMOVOY_ENV_FILE'])
    checkpoint = target.with_name('configure.partial.json')
    old = dict(dotenv_values(target)) if target.exists() else {}
    if not old and checkpoint.exists():
        old = json.loads(checkpoint.read_text(encoding='utf-8'))
    def ask(key, label, default='', secret=False):
        while True:
            prompt = label + (' [Enter: сохранить]' if old.get(key) else f' [{default}]') + ': '
            value = (getpass.getpass(prompt) if secret else input(prompt)).strip() or old.get(key) or default
            try:
                if key=='BOT_TOKEN':
                    from aiogram.utils.token import validate_token
                    validate_token(value)
                if key=='ADMIN_USER_ID':
                    if int(value)<=0 or str(value)==old['BOT_TOKEN'].split(':')[0]:raise ValueError()
                if key=='ALLOWED_USER_IDS':
                    ids={int(x.strip()) for x in value.split(',')}
                    if any(x<=0 for x in ids) or int(old['ADMIN_USER_ID']) not in ids:raise ValueError()
                if key=='AI_PROVIDER' and value not in {'off','ollama','deepseek','gemini'}:raise ValueError()
                if key in {'DEEPSEEK_API_KEY','DEEPSEEK_MODEL'} and not value:raise ValueError()
                if key=='WEATHER_AUTO_SEND' and value not in {'true','false'}:raise ValueError()
                if key=='WEATHER_LATITUDE' and not -90<=float(value)<=90:raise ValueError()
                if key=='WEATHER_LONGITUDE' and not -180<=float(value)<=180:raise ValueError()
                if key=='FAMILY_TIMEZONE':
                    from zoneinfo import ZoneInfo
                    ZoneInfo(value)
                if key in {'MORNING_DIGEST_TIME','WEATHER_MORNING_TIME'}:
                    h,m=map(int,value.split(':'))
                    if not (0<=h<24 and 0<=m<60):raise ValueError()
            except Exception:
                print('Некорректное значение. Повторите ввод; секреты не выводятся.');continue
            old[key]=value
            atomic_bytes(checkpoint,json.dumps(old,ensure_ascii=False).encode('utf-8'))
            return
    ask('BOT_TOKEN', 'Токен Telegram', secret=True)
    ask('ADMIN_USER_ID', 'Ваш личный Telegram ID владельца (не ID бота)')
    ask('ALLOWED_USER_IDS', 'Разрешённые ID через запятую, включая владельца', old['ADMIN_USER_ID'])
    old.pop('DEFAULT_PEOPLE', None)
    ask('FAMILY_TIMEZONE', 'Часовой пояс', 'Europe/Moscow')
    ask('MORNING_DIGEST_TIME', 'Время утренней сводки', '06:00')
    ask('TELEGRAM_PROXY_URL', 'Прокси Telegram (- = очистить)', secret=True)
    ask('AI_HTTP_PROXY_URL', 'Прокси ИИ (- = очистить)', secret=True)
    ask('AI_PROVIDER', 'ИИ: off / deepseek / gemini / ollama', 'off')
    if old['AI_PROVIDER']=='deepseek':
        consent=input('Разрешить отправку текстовых запросов и явно выбранных документов в DeepSeek? Введите CLOUD YES: ')
        if consent!='CLOUD YES':
            old['AI_PROVIDER']='off';old['CLOUD_AI_CONSENT']='false'
        else:
            old['CLOUD_AI_CONSENT']='true'
            ask('DEEPSEEK_API_KEY', 'Ключ DeepSeek', secret=True)
            ask('DEEPSEEK_BASE_URL', 'URL DeepSeek API', 'https://api.deepseek.com')
            ask('DEEPSEEK_MODEL', 'Точное имя текстовой модели из API')
            ask('DEEPSEEK_VISION_MODEL', 'Модель изображений (пусто = не настроена)')
    if old['AI_PROVIDER']=='gemini':
        consent=input('Разрешить отправку текста и выбранных документов в Gemini? Введите CLOUD YES: ')
        if consent!='CLOUD YES':
            old['AI_PROVIDER']='off';old['CLOUD_AI_CONSENT']='false'
        else:
            old['CLOUD_AI_CONSENT']='true'
            ask('GEMINI_API_KEY', 'Ключ Google Gemini API', secret=True)
            ask('GEMINI_MODEL', 'Модель Gemini', 'gemini-3.8-flash')
    if old['AI_PROVIDER']=='ollama':
        ask('OLLAMA_BASE_URL', 'Ollama URL', 'http://127.0.0.1:11434')
        ask('OLLAMA_TEXT_MODEL', 'Точное имя установленной текстовой модели')
        ask('OLLAMA_VISION_MODEL', 'Точное имя установленной модели изображений')
    stt_root = Path(os.environ['DOMOVOY_ROOT'])/'shared'
    if (stt_root/'stt_models/model-lock.json').exists():
        enable = input('Включить установленное локальное STT small CPU int8? [y/N]: ').strip().lower()=='y'
        old['STT_ENABLED']='true' if enable else 'false'
        old['STT_PYTHON']=str(stt_root/'stt/Scripts/python.exe').replace('\\','/')
        old['STT_MODEL_DIR']=str(stt_root/'stt_models').replace('\\','/')
        old['STT_MODEL']='small';old['STT_BACKEND']='local'
    old.setdefault('STT_ENABLED','false')
    ask('WEATHER_AUTO_SEND','Системная авторассылка погоды: true/false (нужен также личный /weather_on)','false')
    ask('WEATHER_CITY','Город погоды','Москва')
    ask('WEATHER_LATITUDE','Широта','55.7558')
    ask('WEATHER_LONGITUDE','Долгота','37.6176')
    ask('WEATHER_MORNING_TIME','Время погоды','06:00')
    old['FAMILY_EQUAL_ACCESS']='false'
    for k in ('TELEGRAM_PROXY_URL', 'AI_HTTP_PROXY_URL'):
        if old.get(k) == '-': old[k] = ''
    for k in ('DATABASE_PATH', 'ATTACHMENTS_DIR'):
        old[k] = os.environ[k].replace('\\', '/')
    old['ALLOW_GROUP_CHATS'] = 'false'
    old['DOCLING_PYTHON'] = str(Path(os.environ['DOMOVOY_ROOT'])/'shared/docling/Scripts/python.exe').replace('\\','/')
    Settings(_env_file=None, **old)
    data = ''.join(k+'='+json.dumps(str(v or ''), ensure_ascii=False)+'\n' for k,v in old.items())
    atomic_bytes(target, data.encode('utf-8'))
    checkpoint.unlink(missing_ok=True)
    print('CONFIGURATION=PASS (проверка сети выполняется отдельно)')


async def notify():
    # Only fixed operational text. No exception/log/database content is sent.
    from .config import get_settings
    from aiogram import Bot
    from aiogram.client.session.aiohttp import AiohttpSession
    s = get_settings()
    bot = Bot(s.bot_token, session=AiohttpSession(proxy=s.telegram_proxy_url or None, timeout=10))
    try:
        await bot.send_message(s.admin_user_id, 'Домовой: обновление не прошло проверку. Выполнена попытка отката. Проверьте STATUS и CHECK на сервере.')
    finally:
        await bot.session.close()


async def diagnose():
    from .config import get_settings
    from .ai_providers import get_runtime_provider_name, provider_status
    from aiogram import Bot
    from aiogram.client.session.aiohttp import AiohttpSession
    from urllib.parse import urlsplit
    from .db import connection
    from .migrations import SCHEMA_VERSION
    s=get_settings();result={}
    async with connection() as db:
        result['database_integrity']='PASS' if (await (await db.execute('PRAGMA integrity_check')).fetchone())[0]=='ok' else 'FAIL'
        result['schema']='PASS' if (await (await db.execute('SELECT MAX(version) FROM schema_version')).fetchone())[0]==SCHEMA_VERSION else 'FAIL'
    active=await get_runtime_provider_name()
    for name in ('ollama','deepseek','gemini'):
        status=await provider_status(name,live=True)
        result['provider_'+name]='PASS' if status.reachable else ('FAIL' if name==active else 'WARN:optional_unavailable')
    for label,value in [('telegram_proxy',s.telegram_proxy_url),('ai_proxy',s.ai_http_proxy)]:
        if not value: result[label]='PASS:direct';continue
        try:
            u=urlsplit(value)
            _,writer=await asyncio.wait_for(asyncio.open_connection(u.hostname,u.port or (443 if u.scheme=='https' else 1080 if u.scheme.startswith('socks') else 80)),timeout=5)
            writer.close();await writer.wait_closed();result[label]='PASS'
        except Exception:result[label]='FAIL'
    bot=Bot(s.bot_token,session=AiohttpSession(proxy=s.telegram_proxy_url or None,timeout=15))
    try:
        await bot.get_me(request_timeout=15);result['telegram_getMe']='PASS'
    except Exception:result['telegram_getMe']='FAIL'
    finally:await bot.session.close()
    print(json.dumps(result))


def main():
    p = argparse.ArgumentParser(); p.add_argument('command', choices=['migrate','health','offline-health','configure','notify','diagnose']); a=p.parse_args()
    try:
        if a.command == 'configure': configure()
        else:
            fn = {'migrate':initialize, 'health':health, 'offline-health':lambda:health(False), 'notify':notify, 'diagnose':diagnose}[a.command]
            asyncio.run(fn())
    except Exception as exc:
        # Pydantic exceptions contain input values, including credentials.
        print('OPERATION=FAIL type='+type(exc).__name__, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
