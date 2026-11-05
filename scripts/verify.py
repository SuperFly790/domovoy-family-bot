"""Offline release gate; real credentials and live database are never used."""
from __future__ import annotations
import ast
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def main():
    root=Path(__file__).resolve().parents[1]
    from scripts.repo_guard import guard
    guard(root)
    for folder in ('app','deploy','scripts','tests'):
        for file in (root/folder).rglob('*.py'):
            ast.parse(file.read_text(encoding='utf-8-sig'),filename=str(file))
    tests=['self_test','manual_editor_smoke','usage_meter_self_test','v031_test_smoke','v031_test3_smoke','v031_test4_period_smoke','v031_test41_holiday_import_smoke','v031_test42_auto_import_smoke','v031_test42_conversation_smoke','v031_test5_provider_smoke','v031_test5_static_safety']
    with tempfile.TemporaryDirectory(prefix='domovoy_verify_') as td:
        env=os.environ.copy()
        env.update(BOT_TOKEN='123456:TEST_TOKEN',ADMIN_USER_ID='1001',ALLOWED_USER_IDS='1001,1002',FAMILY_TIMEZONE='Europe/Moscow',DEFAULT_PEOPLE='Тимур,Нина,Семья',DATABASE_PATH=str(Path(td)/'test.db'),ATTACHMENTS_DIR=str(Path(td)/'attachments'),DOMOVOY_ENV_FILE=str(Path(td)/'absent.env'),AI_PROVIDER='ollama',DEEPSEEK_API_KEY='',PYTHONUTF8='1',PYTHONIOENCODING='utf-8',PYTHONDONTWRITEBYTECODE='1')
        for key in ('DOMOVOY_ROOT','DOMOVOY_RELEASE','DOMOVOY_NONCE','TELEGRAM_PROXY_URL','AI_HTTP_PROXY_URL','AI_HTTP_PROXY'): env.pop(key,None)
        for module in tests:
            subprocess.run([sys.executable,'-m','scripts.'+module],cwd=root,env=env,check=True,timeout=120)
        subprocess.run([sys.executable,'-m','unittest','discover','-s','tests','-v'],cwd=root,env=env,check=True,timeout=180)
    print('VERIFY_OVERALL=PASS')


if __name__=='__main__': main()
