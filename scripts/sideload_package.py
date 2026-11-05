"""Install a checksum-verified complete release tree using existing rollback engine.

NO REMOTE DOWNLOAD OR TELEGRAM POLLING during preflight.
The source is fully verified before any live process is touched.
"""
from __future__ import annotations
import argparse
import hashlib
from pathlib import Path
import shutil
import sys
from deploy.engine import Engine, verify_tree, Failure, run
from deploy.common import Lock


def stt_patch(current: bool, env_text: str, python_path: str, model_path: str) -> dict[str, str]:
    # Only an absent STT_ENABLED is enabled on upgrade; an explicit false is respected.
    choice = any(line.strip().split('=', 1)[0].strip().upper() == 'STT_ENABLED'
                 for line in env_text.splitlines()
                 if '=' in line and not line.lstrip().startswith('#'))
    if current:
        # Upgrade: STT configuration belongs to the operator. Do not overwrite
        # paths/models, especially when STT_ENABLED was explicitly disabled.
        return {} if choice else {'STT_ENABLED': 'true'}
    return {'STT_PYTHON': python_path.replace(chr(92), '/'),
            'STT_MODEL_DIR': model_path.replace(chr(92), '/'),
            'STT_MODEL': 'small', 'STT_BACKEND': 'local',
            'STT_ENABLED': 'true', 'WEATHER_AUTO_SEND': 'false',
            'FAMILY_EQUAL_ACCESS': 'false'}


def install(root: str, source: str, stt_python: str = '', stt_model_dir: str = '') -> str:
    origin = Path(source).resolve(strict=True)
    target = Path(root).resolve()
    if origin.is_relative_to(target) or target.is_relative_to(origin):
        raise Failure('UNSAFE_SOURCE_LOCATION')
    manifest = verify_tree(origin)
    digest = hashlib.sha256((origin/'release-manifest.json').read_bytes()).hexdigest()
    version = manifest['version']
    item = {'version': version, 'commit': digest[:40], 'id': f'v{version}_{digest[:12]}', 'tag': f'local-bundle/v{version}'}
    e = Engine(target)
    e.layout()
    with Lock(e.root/'locks/maintenance.lock'):
        e.recover()
        current = e.active()
        if current:
            current_v = tuple(int(x) for x in current['version'].split('.'))
            version_v = tuple(int(x) for x in version.split('.'))
            if version_v <= current_v:
                raise Failure('NO_DOWNGRADE_OR_REINSTALL_OF_ACTIVE_VERSION')
        if not e.config.get('python') or not Path(e.config['python']).is_file():
            raise Failure('INSTALL_CONFIG_PYTHON_MISSING')
        destination = e.release(item)
        if destination.exists():
            raise Failure('RELEASE_ID_EXISTS_REFUSE_OVERWRITE')
        if shutil.disk_usage(e.root).free < 3 * 1024**3:
            raise Failure('DISK_FREE_UNDER_3_GIB')
        # Copy into immutable version directory, build venv at final path (Windows cannot relocate venv).
        shutil.copytree(origin,destination)
        try:
            # Phase labels are fixed strings: safe to share without exposing secrets.
            print('LOCAL_STAGE_PHASE=verify_tree', flush=True)
            verify_tree(destination)
            print('LOCAL_STAGE_PHASE=venv', flush=True)
            run([e.config['python'],'-m','venv',destination/'.venv'],timeout=180)
            print('LOCAL_STAGE_PHASE=pip_install', flush=True)
            run([e.python(item),'-m','pip','install','--disable-pip-version-check','-r',destination/'requirements.txt'],timeout=1200)
            # Full regression suite on isolated dummy data before real DB/config.
            print('LOCAL_STAGE_PHASE=offline_verify', flush=True)
            run([e.python(item),'-m','scripts.verify'],cwd=destination,timeout=900)
            # First install: must collect secrets. Never write them in release tree.
            if not (e.shared/'.env').exists():
                print('LOCAL_STAGE_PHASE=first_time_configure', flush=True)
                e.ops(item,'configure',interactive=True)
            print('LOCAL_STAGE_PHASE=trial_migration', flush=True)
            e.trial(item)
        except BaseException:
            # Preserve active application. Candidate can be diagnosed after failure.
            e.event('LOCAL_PACKAGE_STAGING_FAILED_LIVE_UNCHANGED')
            raise
        # Engine.cutover owns journal, SQLite snapshot, readiness check and rollback.
        # Configure STT in the same snapshot-protected cutover transaction.
        # Never restart a newly activated release with an unjournaled .env edit.
        patch = {}
        if stt_python or stt_model_dir:
            if not stt_python or not stt_model_dir:
                raise Failure('INCOMPLETE_STT_CONFIGURATION')
            p = Path(stt_python)
            model = Path(stt_model_dir)
            if not p.is_file() or not model.is_dir():
                raise Failure('STT_NOT_PROVISIONED')
            env_path = e.shared/'.env'
            env_text = env_path.read_text(encoding='utf-8-sig') if env_path.is_file() else ''
            patch = stt_patch(bool(current), env_text, str(p), str(model))
        # During controlled v0.8.11 rollout keep the experimental editor OFF.
        # Config is updated inside cutover AFTER the DB/config snapshot and is
        # restored transactionally by the existing rollback engine.
        patch['AI_EDIT_V0811_ENABLED'] = 'false'
        e.cutover(item, config_updates=patch)
        return item['id']


def main() -> int:
    p=argparse.ArgumentParser()
    p.add_argument('--root',required=True)
    p.add_argument('--source',required=True)
    p.add_argument('--stt-python',default='')
    p.add_argument('--stt-model-dir',default='')
    a=p.parse_args()
    phase = 'sideload_init'
    try:
        print('LOCAL_PACKAGE_STAGED_CANDIDATE',flush=True)
        print('LOCAL_INSTALL_PASS release='+install(a.root,a.source,a.stt_python,a.stt_model_dir),flush=True)
        return 0
    except Exception as e:
        # Do not print exception contents (paths, secrets can leak).
        print('LOCAL_INSTALL_FAILED type='+type(e).__name__,file=sys.stderr,flush=True)
        return 1

if __name__=='__main__': sys.exit(main())
