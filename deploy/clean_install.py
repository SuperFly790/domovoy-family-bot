"""Offline bundled application install. Internet is only used for declared dependencies."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from .engine import Engine, verify_tree
from .common import Lock, atomic_json

ROOT=Path(r'C:\BOTS\Domovoy')
MARKER='domovoy-clean-0.1'

def install(source):
    source=Path(source).resolve()
    verify_tree(source)
    root=ROOT
    marker=root/'clean-install.json'
    state=json.loads(marker.read_text(encoding='utf-8-sig')) if marker.exists() else {}
    if state.get('product')!=MARKER:raise RuntimeError('ROOT_NOT_PREPARED_BY_CLEAN_INSTALLER')
    with Lock(root/'locks/maintenance.lock'):
        e=Engine(root);e.layout();e.recover()
        if e.active():
            e.start();e.healthy(e.active());print('INSTALL_ALREADY_PRESENT=PASS');return
        digest=hashlib.sha256((source/'release-manifest.json').read_bytes()).hexdigest()
        version=(source/'VERSION').read_text(encoding='utf-8').strip()
        item={'id':'v'+version+'_'+digest[:12],'version':version,'commit':digest,'tag':'bundled/v'+version}
        dest=e.release(item)
        # Resume uses a deterministic immutable source identity. Venv is never moved.
        if not dest.exists():
            shutil.copytree(source,dest,ignore=shutil.ignore_patterns('__pycache__','.venv','*.pyc'))
        manifest=json.loads((source/'release-manifest.json').read_text())
        for name,digest_expected in manifest['files'].items():
            file=dest/name
            if not file.is_file() or hashlib.sha256(file.read_bytes()).hexdigest()!=digest_expected:
                raise RuntimeError('RESUME_SOURCE_MISMATCH')
        for file in dest.rglob('*'):
            rel=file.relative_to(dest)
            if file.is_symlink():raise RuntimeError('LINK_IN_RELEASE')
            if file.is_file() and not any(x in {'.venv','__pycache__'} for x in rel.parts) and rel.as_posix() not in set(manifest['files'])|{'release-manifest.json'}:
                raise RuntimeError('UNEXPECTED_RELEASE_FILE')
        py=e.python(item)
        if not py.exists():subprocess.run([sys.executable,'-m','venv',dest/'.venv'],check=True)
        done=dest/'.venv/dependencies.complete'
        if not done.exists():
            subprocess.run([py,'-m','pip','install','--disable-pip-version-check','-r',dest/'requirements.txt'],check=True)
            subprocess.run([py,'-m','pip','check'],check=True)
            done.write_text(version+'\n')
        if not (e.shared/'.env').exists():e.ops(item,'configure',interactive=True)
        e.trial(item)
        e.cutover(item)
        print('INSTALL_RUNTIME=PASS; LIVE_TELEGRAM_REQUIRES_USER_SMOKE')
        print(e.snapshot())

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--source',required=True);a=p.parse_args()
    try:install(a.source)
    except Exception as exc:
        print('INSTALL_FAIL:'+type(exc).__name__)
        raise SystemExit(1)
