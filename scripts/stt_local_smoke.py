"""Local-only STT smoke test for an isolated Windows VM/shadow tree.

Usage: python scripts/stt_local_smoke.py --file SYNTHETIC.ogg --python PATH_TO_STT_PYTHON
No Telegram, DeepSeek, Bot token, database or HTTP client required.
The model may download once on first run. Transcript is printed only to this console.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument('--file', required=True, type=Path)
    p.add_argument('--python', default=sys.executable)
    p.add_argument('--model', default='small', choices=['tiny','base','small','medium','large-v2','large-v3','large-v3-turbo'])
    p.add_argument('--model-dir', required=True)
    a = p.parse_args()
    if not a.file.is_file() or a.file.stat().st_size > 15 * 1024 * 1024:
        print('SMOKE_FAIL: missing or oversized local test file')
        return 2
    env = {k:v for k,v in os.environ.items() if k.upper() in {
        'PATH','SYSTEMROOT','WINDIR','TEMP','TMP','USERPROFILE','LOCALAPPDATA',
        'APPDATA','PROGRAMDATA','HOMEDRIVE','HOMEPATH','SYSTEMDRIVE','PYTHONIOENCODING'}}
    env['HF_HUB_OFFLINE']='1'
    try:
        result = subprocess.run(
            [a.python, '-m','app.stt_worker','--model',a.model,'--model-dir',str(Path(a.model_dir).resolve()),
             '--language','ru','--max-seconds','180','--max-bytes',str(15*1024*1024)],
            input=a.file.read_bytes(),cwd=ROOT,env=env,
            capture_output=True,timeout=240,check=False,
        )
        output=json.loads(result.stdout.decode('utf-8'))
        if result.returncode != 0 or output.get('ok') is not True:
            print('SMOKE_FAIL:', output.get('error','STT_WORKER_FAILED'))
            return 1
        print('SMOKE_OK; recognized text below (local console only):')
        print(output['text'])
        return 0
    except (OSError,ValueError,subprocess.TimeoutExpired,UnicodeError):
        print('SMOKE_FAIL: local worker could not be run or returned invalid data')
        return 1


if __name__=='__main__':
    raise SystemExit(main())
