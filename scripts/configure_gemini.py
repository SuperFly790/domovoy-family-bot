"""Admin-only, offline, secret-safe Gemini API configuration.

Does not activate Gemini or restart the bot. Use Telegram Settings > AI after
restarting the deployed service. Never print secrets or the .env contents.
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
from pathlib import Path
import re
import sys
import time

from deploy.common import atomic_bytes

KEY_RE = re.compile(r"^[A-Za-z0-9_\-.]{16,256}$")
MODEL_RE = re.compile(r"^gemini-[a-z0-9._-]{3,70}$")


def update_env(src: str, key: str, model: str) -> str:
    """Preserve all existing variables, settings and comments; replace only 3 keys."""
    if not KEY_RE.fullmatch(key):
        raise ValueError("INVALID_GEMINI_KEY_FORMAT")
    if not MODEL_RE.fullmatch(model):
        raise ValueError("INVALID_GEMINI_MODEL")
    updates = {'GEMINI_API_KEY': key, 'GEMINI_MODEL': model, 'CLOUD_AI_CONSENT': 'true'}
    changed = set()
    lines = []
    for line in src.splitlines():
        name = line.split('=', 1)[0].strip() if '=' in line and not line.lstrip().startswith('#') else ''
        if name in updates:
            if name not in changed:
                lines.append(name + '=' + json.dumps(updates[name], ensure_ascii=False))
                changed.add(name)
            continue
        lines.append(line)
    for name, val in updates.items():
        if name not in changed:
            lines.append(name + '=' + json.dumps(val, ensure_ascii=False))
    return '\n'.join(lines) + '\n'


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument('--root', default=r'C:\BOTS\Domovoy')
    args = p.parse_args()
    root = Path(args.root).resolve()
    if os.name != 'nt' or root != Path(r'C:\BOTS\Domovoy').resolve():
        print('CONFIG_GEMINI=FAIL WINDOWS_EXPECTED_ROOT_REQUIRED')
        return 1
    import ctypes
    if not ctypes.windll.shell32.IsUserAnAdmin():
        print('CONFIG_GEMINI=FAIL RUN_AS_ADMINISTRATOR')
        return 1
    pointer = root / 'shared/state/active_release.json'
    try:
        version = str(json.loads(pointer.read_text('utf-8-sig')).get('version'))
    except (OSError, ValueError, KeyError):
        print('CONFIG_GEMINI=FAIL ACTIVE_RELEASE_UNAVAILABLE')
        return 1
    if version != '0.8.13':
        print('CONFIG_GEMINI=FAIL VERSION_NOT_0_8_13')
        return 1
    env = root / 'shared/.env'
    if not env.is_file():
        print('CONFIG_GEMINI=FAIL CONFIG_MISSING')
        return 1
    print('Gemini API key is entered locally; it will NOT be printed.')
    confirm = input('Cloud AI: send family message content and selected documents to Google? Type YES: ')
    if confirm != 'YES':
        print('CONFIG_GEMINI=CANCELLED')
        return 0
    model = (input('Gemini model [gemini-3.8-flash]: ').strip() or 'gemini-3.8-flash')
    key = getpass.getpass('Gemini API key (hidden): ').strip()
    key_again = getpass.getpass('Repeat key (hidden): ').strip()
    if key != key_again:
        print('CONFIG_GEMINI=FAIL KEY_CONFIRMATION_MISMATCH')
        return 1
    try:
        original = env.read_text('utf-8-sig')
        updated = update_env(original, key, model)
    except (OSError, ValueError):
        print('CONFIG_GEMINI=FAIL VALIDATION_OR_READ')
        return 1
    if updated == original:
        print('CONFIG_GEMINI=UNCHANGED')
        return 0
    # Retain the old file protected by inherited SYSTEM/Administrators NTFS ACL.
    backup_dir = root / 'shared/backups' / ('gemini_env_' + time.strftime('%Y%m%d_%H%M%S'))
    try:
        backup_dir.mkdir(parents=True, exist_ok=False)
        atomic_bytes(backup_dir / 'env.backup', original.encode('utf-8'))
        atomic_bytes(env, updated.encode('utf-8'))
    except OSError:
        print('CONFIG_GEMINI=FAIL WRITE_OR_BACKUP_FAILED')
        return 1
    print('CONFIG_GEMINI=PASS')
    print('BOT_RESTART_REQUIRED=YES')
    print('PROVIDER_AUTO_SWITCH=NO')
    return 0

if __name__ == '__main__':
    sys.exit(main())
