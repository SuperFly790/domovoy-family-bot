from __future__ import annotations
import asyncio
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import time
from deploy.common import atomic_json


def redact(value: str) -> str:
    from .config import get_settings
    s = get_settings()
    secrets = (s.bot_token, s.deepseek_api_key, s.gemini_api_key, s.telegram_proxy_url,
               s.ai_http_proxy, s.weather_yandex_api_key)
    # Providers strip API keys before transmitting them; match those forms too.
    variants = {v for secret in secrets if secret for v in (secret, secret.strip()) if v}
    for secret in sorted(variants, key=len, reverse=True):
        value = value.replace(secret, '[REDACTED]')
    value = re.sub(r'\b\d{5,}:[A-Za-z0-9_-]{15,}', '[TOKEN]', value)
    return re.sub(r'(?i)(?:https?|socks5h?)://[^\s/@]+:[^\s/@]+@', '[PROXY]@', value)


class SafeFormatter(logging.Formatter):
    def format(self, record):
        return redact(super().format(record))


def configure_logging():
    root = logging.getLogger()
    root.handlers.clear()
    path = os.environ.get('DOMOVOY_ROOT')
    handler = RotatingFileHandler(Path(path)/'shared/logs/bot.log', maxBytes=5_000_000, backupCount=5, encoding='utf-8') if path else logging.StreamHandler()
    handler.setFormatter(SafeFormatter('%(asctime)s %(levelname)s %(name)s %(message)s'))
    root.addHandler(handler); root.setLevel(logging.INFO)
    logging.getLogger('httpx').setLevel(logging.WARNING)


async def heartbeat():
    root = os.environ.get('DOMOVOY_ROOT')
    if not root:
        return
    while True:
        atomic_json(Path(root)/'shared/state/ready.json', {
            'pid': os.getpid(), 'release': os.environ['DOMOVOY_RELEASE'],
            'nonce': os.environ['DOMOVOY_NONCE'], 'time': time.time(), 'ready': True,
        })
        await asyncio.sleep(5)


def maintenance_pending() -> bool:
    root = os.environ.get('DOMOVOY_ROOT')
    return bool(root and (Path(root)/'shared/state/transaction.json').exists())
