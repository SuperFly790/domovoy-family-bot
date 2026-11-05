"""Stable stdlib deployment engine, protocol 1. Never import candidate application.
All mutations serialize via maintenance.lock. Journal survives power loss.
"""
from __future__ import annotations
import argparse
import ast
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid
from deploy.process_job import ProcessJob
from deploy.common import Lock, atomic_bytes, atomic_json, backup_sqlite, read_json, restore_sqlite, within

PROTOCOL = 1
REPOSITORY = 'https://github.com/SuperFly790/domovoy-family-bot.git'
TAG = re.compile(r'^stable/v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$')
ID = re.compile(r'^v\d+\.\d+\.\d+_[a-f0-9]{12}$')


class Failure(RuntimeError):
    pass


def run(args, *, cwd=None, env=None, timeout=120, interactive=False):
    flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' and not interactive else 0
    result = subprocess.run([str(a) for a in args], cwd=cwd, env=env, timeout=timeout,
                            capture_output=not interactive, text=True, encoding='utf-8', errors='replace', creationflags=flags)
    if result.returncode:
        # Never relay subprocess stderr: HTTP/proxy/config errors can contain secrets.
        raise Failure('COMMAND_FAILED '+Path(str(args[0])).name+' exit='+str(result.returncode))
    return result.stdout or ''


def verify_tree(tree: Path):
    manifest = read_json(tree/'release-manifest.json')
    if not manifest or manifest['updater_protocol'] != PROTOCOL:
        raise Failure('UPDATER_PROTOCOL_UNSUPPORTED')
    if manifest['version'] != (tree/'VERSION').read_text().strip():
        raise Failure('VERSION_MISMATCH')
    # Ensure the visible /start and /status version cannot drift from VERSION.
    init_py = tree/'app'/'__init__.py'
    if init_py.is_file():
        try:
            version_values = [node.value.value for node in ast.parse(init_py.read_text(encoding='utf-8-sig')).body
                              if isinstance(node, ast.Assign)
                              and any(isinstance(target, ast.Name) and target.id == '__version__' for target in node.targets)
                              and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)]
        except (SyntaxError, UnicodeError) as exc:
            raise Failure('APP_VERSION_INVALID') from exc
        if version_values != [manifest['version']]:
            raise Failure('APP_VERSION_MISMATCH')
    for name, expected in manifest['files'].items():
        p = within(tree, tree/name)
        if p.is_symlink() or not p.is_file() or hashlib.sha256(p.read_bytes()).hexdigest() != expected:
            raise Failure('MANIFEST_HASH_MISMATCH')
    actual = {p.relative_to(tree).as_posix() for p in tree.rglob('*') if p.is_file() and '__pycache__' not in p.relative_to(tree).parts}
    if actual != set(manifest['files']) | {'release-manifest.json'}:
        raise Failure('UNMANIFESTED_FILES')
    return manifest


def extract_archive(archive: Path, dest: Path):
    with tarfile.open(archive) as tar:
        for member in tar.getmembers():
            path = within(dest, dest/member.name)
            if not (member.isfile() or member.isdir()):
                raise Failure('ARCHIVE_LINK_OR_SPECIAL_FILE')
            if member.isdir(): path.mkdir(parents=True, exist_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                with tar.extractfile(member) as src, path.open('wb') as out:
                    shutil.copyfileobj(src, out)


class Engine:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.shared = self.root/'shared'
        self.state = self.shared/'state'
        self.pointer = self.state/'active_release.json'
        self.journal = self.state/'transaction.json'
        self.db = self.shared/'data/family.db'
        self.config = read_json(self.root/'launcher/install.json', {})

    def layout(self):
        for p in ('launcher','releases','staging','locks','shared/data/attachments','shared/logs','shared/backups','shared/state','shared/ssh'):
            (self.root/p).mkdir(parents=True, exist_ok=True)

    def event(self, code):
        # Structured operational codes only; no raw subprocess output.
        line = json.dumps({'time':time.time(), 'code':code})+'\n'
        path = self.shared/'logs/deployment.jsonl'
        if path.exists() and path.stat().st_size > 2_000_000:
            os.replace(path, path.with_suffix('.previous.jsonl'))
        with path.open('a', encoding='utf-8') as f: f.write(line)
        print(code, flush=True)

    def active(self):
        return read_json(self.pointer)

    def release(self, item):
        if not item or not ID.fullmatch(item['id']): raise Failure('INVALID_RELEASE_POINTER')
        return within(self.root/'releases', self.root/'releases'/item['id'])

    def python(self, item):
        return self.release(item)/'.venv'/('Scripts/python.exe' if os.name=='nt' else 'bin/python')

    def env(self, db=None):
        env = os.environ.copy()
        env.update(DOMOVOY_ROOT=str(self.root), DOMOVOY_ENV_FILE=str(self.shared/'.env'),
                   DATABASE_PATH=str(db or self.db), ATTACHMENTS_DIR=str(self.shared/'data/attachments'), PYTHONUTF8='1', PYTHONIOENCODING='utf-8')
        # Environment supplied by a shell must not override service credentials.
        config_keys={'BOT_TOKEN','DEEPSEEK_API_KEY','ADMIN_USER_ID','ALLOWED_USER_IDS','AI_PROVIDER','TELEGRAM_PROXY_URL','AI_HTTP_PROXY_URL','AI_HTTP_PROXY'}
        cfg_file=self.shared/'.env'
        if cfg_file.is_file():
            for line in cfg_file.read_text(encoding='utf-8-sig').splitlines():
                key=line.split('=',1)[0].strip()
                if re.fullmatch('[A-Za-z_][A-Za-z0-9_]*',key): config_keys.add(key.upper())
        reserved={'DATABASE_PATH','ATTACHMENTS_DIR','DOMOVOY_ROOT','DOMOVOY_ENV_FILE','PYTHONUTF8','PYTHONIOENCODING'}
        for key in list(env):
            if key.upper() in config_keys-reserved: env.pop(key,None)
        return env

    def ops(self, item, command, db=None, interactive=False):
        return run([self.python(item), '-m','app.ops',command], cwd=self.release(item),env=self.env(db), timeout=None if interactive else 180, interactive=interactive)

    def git(self, *args):
        # Public HTTPS only. Never read an operator's SSH identity or Git credential store.
        if not self.config.get('git'):
            raise Failure('GIT_NOT_CONFIGURED')
        env = {k: v for k, v in os.environ.items()
               if k.upper() in {'PATH','PATHEXT','SYSTEMROOT','WINDIR','TEMP','TMP','USERPROFILE'}}
        env.update(GIT_TERMINAL_PROMPT='0', GIT_CONFIG_NOSYSTEM='1',
                   GIT_CONFIG_GLOBAL=os.devnull, GCM_INTERACTIVE='never',
                   GIT_LFS_SKIP_SMUDGE='1', GIT_ASKPASS='', SSH_ASKPASS='')
        return run([self.config['git'], '-c', 'credential.helper=',
                    '-c', 'protocol.ssh.allow=never', '-c', 'protocol.file.allow=never',
                    '-c', 'protocol.ext.allow=never', *args], env=env, timeout=180)

    def discover(self):
        text = self.git('ls-remote','--tags',REPOSITORY,'refs/tags/stable/v*')
        found = {}
        for line in text.splitlines():
            sha, ref = line.split()
            name = ref.removeprefix('refs/tags/').removesuffix('^{}')
            m = TAG.fullmatch(name)
            if not m: continue
            v = tuple(map(int,m.groups()))
            # Annotated tag peeled commit wins over tag object.
            if v not in found or ref.endswith('^{}'): found[v] = {'tag':name,'commit':sha,'version':'.'.join(m.groups())}
        if not found: raise Failure('NO_CI_APPROVED_STABLE_TAG')
        candidate = found[max(found)]
        candidate['id'] = 'v'+candidate['version']+'_'+candidate['commit'][:12]
        if not re.fullmatch('[0-9a-f]{40}', candidate['commit']): raise Failure('INVALID_COMMIT')
        current = self.active()
        if current and tuple(map(int,current['version'].split('.'))) >= max(found): return None
        failed = read_json(self.state/'failed.json', {})
        if candidate['commit'] in failed: return None
        return candidate

    def stage(self, item):
        if shutil.disk_usage(self.root).free < 3*1024**3: raise Failure('DISK_FREE_UNDER_3_GIB')
        repo = self.root/'repo'
        if not repo.exists(): self.git('init','--bare',str(repo))
        self.git('--git-dir',str(repo),'fetch','--no-tags',REPOSITORY,'refs/tags/'+item['tag'])
        sha = self.git('--git-dir',str(repo),'rev-parse','FETCH_HEAD^{commit}').strip()
        if sha != item['commit']: raise Failure('TAG_MOVED_DURING_FETCH')
        # New folder even after an interrupted staging. Never reuse half-installed venv.
        stage = self.root/'staging'/uuid.uuid4().hex
        stage.mkdir()
        try:
            archive = stage/'source.tar'
            self.git('--git-dir',str(repo),'archive','--format=tar','--output='+str(archive),sha)
            source = stage/'source'; source.mkdir()
            extract_archive(archive,source)
            manifest = verify_tree(source)
            if manifest['version'] != item['version']: raise Failure('TAG_VERSION_MISMATCH')
            dest = self.release(item)
            # Never overwrite any active/previous release, even after partial failure.
            if dest.exists():
                protected = [self.active(),read_json(self.state/'previous.json',{}).get('old')]
                if any(x and x['id']==item['id'] for x in protected): raise Failure('RELEASE_IN_USE')
                shutil.rmtree(dest)
            shutil.move(str(source),dest)
            # Build venv at its final path: Windows venv launchers are not relocatable.
            run([self.config['python'],'-m','venv',dest/'.venv'],timeout=180)
            py = self.python(item)
            run([py,'-m','pip','install','--disable-pip-version-check','-r',dest/'requirements.txt'], timeout=900)
            run([py,'-m','scripts.verify'], cwd=dest, timeout=600)
            return item
        finally:
            shutil.rmtree(stage)

    def trial(self, item):
        with tempfile.TemporaryDirectory(dir=self.root/'staging') as td:
            copy = Path(td)/'trial.db'
            if self.db.exists(): backup_sqlite(self.db,copy)
            self.ops(item,'migrate',db=copy)
            self.ops(item,'offline-health',db=copy)

    def task(self, verb, name='Domovoy.Bot'):
        # No inline PS generated from paths; schtasks takes an argument vector.
        return run(['schtasks.exe', '/'+verb,'/TN',name],timeout=30)

    def task_enabled(self, enabled):
        return run(['schtasks.exe','/Change','/TN','Domovoy.Bot','/ENABLE' if enabled else '/DISABLE'])

    def stop(self):
        atomic_bytes(self.state/'stop',b'stop')
        self.task_enabled(False)
        deadline = time.monotonic()+65
        while True:
            try:
                with Lock(self.root/'locks/launcher.lock'), Lock(self.root/'locks/bot.lock'): break
            except RuntimeError:
                if time.monotonic()>deadline: raise Failure('STOP_TIMEOUT_NO_DB_TOUCH')
                time.sleep(0.5)
        # Supervisor has exited; ending task now cannot leave an orphan child.
        try: self.task('End')
        except Failure: self.event('TASK_ALREADY_STOPPED')
        (self.state/'ready.json').unlink(missing_ok=True)

    def start(self):
        (self.state/'stop').unlink(missing_ok=True)
        self.task_enabled(True)
        self.task('Run')

    def healthy(self, item):
        deadline = time.monotonic()+100
        stable_since = None
        while time.monotonic()<deadline:
            ready = read_json(self.state/'ready.json',{})
            launch = read_json(self.state/'process.json',{})
            valid = (ready.get('release')==item['id'] and ready.get('nonce')==launch.get('nonce')
                     and time.time()-ready.get('time',0)<15)
            if valid and launch.get('supervisor_pid'):
                from deploy.readiness import alive
                valid = alive(ready.get('pid')) and alive(launch['supervisor_pid'])
            if valid:
                if stable_since is None: stable_since = time.monotonic()
                if time.monotonic()-stable_since>=12:
                    self.ops(item,'health')
                    return
            else: stable_since=None
            time.sleep(1)
        raise Failure('STARTUP_HEALTH_FAILED')

    def snapshot(self):
        name = time.strftime('%Y%m%dT%H%M%SZ',time.gmtime())+'_'+uuid.uuid4().hex[:8]
        path = self.shared/'backups'/name; path.mkdir()
        if self.db.exists(): backup_sqlite(self.db,path/'family.db')
        if (self.shared/'.env').exists(): shutil.copy2(self.shared/'.env',path/'config.env')
        atomic_json(path/'backup.json',{'created':time.time(),'active':self.active(),'db_exists':self.db.exists()})
        return str(path.relative_to(self.root))

    def restore_snapshot(self, name):
        path = within(self.shared/'backups', self.root/name)
        meta = read_json(path/'backup.json')
        if not meta: raise Failure('BACKUP_METADATA_MISSING')
        with Lock(self.root/'locks/bot.lock'):
            if meta['db_exists']: restore_sqlite(path/'family.db', self.db)
            else:
                for s in ('','-wal','-shm'): Path(str(self.db)+s).unlink(missing_ok=True)
            if (path/'config.env').exists(): atomic_bytes(self.shared/'.env',(path/'config.env').read_bytes())

    def fail_version(self,item):
        failed=read_json(self.state/'failed.json',{})
        failed[item['commit']]={'version':item['version'],'time':time.time()}
        atomic_json(self.state/'failed.json',failed)

    def write_phase(self, tx, phase):
        tx['phase']=phase
        atomic_json(self.journal,tx)

    def recover(self):
        tx=read_json(self.journal)
        if not tx: return
        self.event('RECOVERY_BEGIN')
        self.stop()
        # Snapshot is recorded before any production mutation; prepared means no mutation.
        if tx.get('backup'): self.restore_snapshot(tx['backup'])
        if not tx.get('old') or tx['old']['commit'] != tx['new']['commit']:
            self.fail_version(tx['new'])
        if tx.get('old'):
            atomic_json(self.pointer,tx['old'])
            self.write_phase(tx,'rollback_starting')
            self.start(); self.healthy(tx['old'])
        else:
            self.pointer.unlink(missing_ok=True)
        atomic_json(self.state/'update_state.json',{'status':'ROLLED_BACK' if tx.get('old') else 'INSTALL_FAILED','failed':tx['new'],'time':time.time()})
        self.journal.unlink()
        self.event('RECOVERY_COMPLETE')

    def patch_env_settings(self, updates):
        """Apply non-secret service settings atomically; caller must snapshot first.

        This intentionally preserves existing credentials and unrelated dotenv rows.
        A failed cutover restores the pre-patch .env from the journal snapshot.
        """
        from .common import atomic_bytes
        path = self.shared/'.env'
        if not path.is_file():
            raise Failure('SERVICE_CONFIG_MISSING')
        replacements = {}
        for name, value in updates.items():
            if not re.fullmatch(r'[A-Z][A-Z0-9_]*', name):
                raise Failure('INVALID_SERVICE_SETTING_NAME')
            replacements[name] = name+'='+json.dumps(str(value),ensure_ascii=False)
        lines = []
        written = set()
        for line in path.read_text(encoding='utf-8-sig').splitlines():
            key = line.split('=',1)[0].strip() if '=' in line else ''
            if key in replacements:
                if key not in written:
                    lines.append(replacements[key])
                    written.add(key)
            else:
                lines.append(line)
        for key in replacements:
            if key not in written:
                lines.append(replacements[key])
        atomic_bytes(path, ('\n'.join(lines)+'\n').encode('utf-8'))

    def cutover(self,item, config_updates=None):
        tx={'old':self.active(),'new':item,'backup':None,'phase':'prepared'}
        atomic_json(self.journal,tx)
        try:
            self.stop()
            tx['backup']=self.snapshot()
            self.write_phase(tx,'backed_up')
            if config_updates:
                self.patch_env_settings(config_updates)
            # A rebooted launcher waits whenever journal is in a mutation phase.
            self.ops(item,'migrate')
            atomic_json(self.pointer,item)
            self.write_phase(tx,'starting')
            self.start(); self.healthy(item)
            atomic_json(self.state/'previous.json',tx)
            atomic_json(self.state/'update_state.json',{'status':'PASS','active':item,'time':time.time()})
            self.journal.unlink()
            self.event('UPDATE_PASS')
        except Exception as exc:
            reason = str(exc) if isinstance(exc, Failure) else type(exc).__name__
            self.event('CUTOVER_CAUSE_'+reason)
            self.event('CUTOVER_FAILED_RECOVERING')
            try:
                self.recover()
            finally:
                old=self.active()
                if old:
                    try: self.ops(old,'notify')
                    except Exception: self.event('ADMIN_NOTIFICATION_UNAVAILABLE')
            raise Failure('UPDATE_ROLLED_BACK_OR_STOPPED') from None
        self.prune()

    def prune(self):
        if not self.active(): return
        keep={self.active()['id']}
        previous=read_json(self.state/'previous.json',{})
        if previous.get('old'): keep.add(previous['old']['id'])
        others=sorted((p for p in (self.root/'releases').iterdir() if p.is_dir() and ID.fullmatch(p.name) and p.name not in keep), key=lambda p:p.stat().st_mtime,reverse=True)
        for p in others[1:]:
            try: shutil.rmtree(within(self.root/'releases',p))
            except OSError: self.event('PRUNE_RELEASE_WARN')
        protected=previous.get('backup')
        backups=sorted((p for p in (self.shared/'backups').iterdir() if p.is_dir() and (p/'backup.json').is_file()), key=lambda p:p.name,reverse=True)
        for p in backups[14:]:
            if str(p.relative_to(self.root))!=protected:
                try: shutil.rmtree(p)
                except OSError: self.event('PRUNE_BACKUP_WARN')

    def update(self, configure=False):
        self.recover()
        item=self.discover()
        if not item:
            if not self.active(): raise Failure('NO_INSTALLABLE_RELEASE_RETRY_REQUIRED')
            self.event('NO_UPDATE')
            return
        try:
            self.stage(item)
            if configure or not (self.shared/'.env').exists(): self.ops(item,'configure',interactive=True)
            self.trial(item)
        except Exception:
            self.fail_version(item); self.event('STAGING_FAILED_LIVE_UNCHANGED')
            raise
        self.cutover(item)

    def rollback(self):
        previous=read_json(self.state/'previous.json')
        if not previous or not previous.get('old'): raise Failure('NO_PREVIOUS_RELEASE')
        print('Откат восстановит базу на момент предыдущего обновления. Более новые записи будут только в резервной копии.')
        if input('Введите RESTORE для продолжения: ')!='RESTORE': raise Failure('CANCELLED')
        self.stop()
        rescue=self.snapshot()
        # Swap transaction directions: recovery can undo failed manual rollback.
        tx={'old':self.active(),'new':previous['old'],'backup':rescue,'phase':'backed_up'}
        atomic_json(self.journal,tx)
        try:
            self.restore_snapshot(previous['backup'])
            atomic_json(self.pointer,previous['old'])
            self.write_phase(tx,'starting'); self.start(); self.healthy(previous['old'])
            self.journal.unlink(); self.fail_version(tx['old'])
            atomic_json(self.state/'update_state.json',{'status':'MANUAL_ROLLBACK_PASS','time':time.time()})
        except Exception:
            self.recover(); raise

    def launch(self):
        with Lock(self.root/'locks/launcher.lock'):
            while not (self.state/'stop').exists():
                tx=read_json(self.journal,{})
                if tx and tx.get('phase') not in {'starting','rollback_starting'}:
                    time.sleep(2); continue
                item=self.active()
                if not item: return
                nonce=uuid.uuid4().hex
                env=self.env(); env.update(DOMOVOY_RELEASE=item['id'],DOMOVOY_NONCE=nonce)
                (self.state/'ready.json').unlink(missing_ok=True)
                # app.service installs a rotating/redacting logger before application import.
                with open(os.devnull,'w') as sink:
                    process=subprocess.Popen([str(self.python(item)),'-m','app.service'],cwd=self.release(item),env=env,stdout=sink,stderr=sink,
                                             creationflags=(subprocess.CREATE_NO_WINDOW | 4) if os.name=='nt' else 0)
                job=ProcessJob(process)
                try:
                    from deploy.process_job import resume_suspended
                    resume_suspended(process)
                    atomic_json(self.state/'process.json',{'pid':process.pid,'redirector_pid':process.pid,'supervisor_pid':os.getpid(),'release':item['id'],'nonce':nonce})
                    while process.poll() is None:
                        if (self.state/'stop').exists():
                            process.terminate()
                            try: process.wait(timeout=15)
                            except subprocess.TimeoutExpired: process.kill(); process.wait(timeout=10)
                            return
                        time.sleep(1)
                    self.event('BOT_EXIT_'+str(process.returncode))
                finally:
                    job.close()
                    if process.poll() is None: process.kill(); process.wait(timeout=10)
                    (self.state/'ready.json').unlink(missing_ok=True)
                # Supervisor retries indefinitely; Task Scheduler also restarts the supervisor.
                for _ in range(30):
                    if (self.state/'stop').exists(): return
                    time.sleep(1)

    def status(self, thorough=False):
        current=self.active()
        result={'active':current,'update':read_json(self.state/'update_state.json',{}),
                'transaction_pending':self.journal.exists(),'disk_free_gib':round(shutil.disk_usage(self.root).free/1024**3,1)}
        ready=read_json(self.state/'ready.json',{})
        process=read_json(self.state/'process.json',{})
        result['heartbeat_fresh']=bool(current and ready.get('release')==current['id'] and ready.get('nonce')==process.get('nonce') and time.time()-ready.get('time',0)<15)
        if thorough:
            checks={'runtime_heartbeat':'PASS' if result['heartbeat_fresh'] else 'FAIL'}
            def check(name, fn):
                try: fn(); checks[name]='PASS'
                except Exception as exc: checks[name]='FAIL:'+type(exc).__name__
            check('release_health',lambda:self.ops(current,'health'))
            try: checks.update(json.loads(self.ops(current,'diagnose')))
            except Exception: checks['runtime_diagnostics']='FAIL'
            checks['release_python']='PASS' if current and self.python(current).is_file() else 'FAIL'
            checks['git_executable']='PASS' if Path(self.config.get('git','missing')).is_file() else 'FAIL'
            if self.config.get('git'):
                check('GitHub_HTTPS',lambda:self.git('ls-remote',REPOSITORY,'HEAD'))
            else:
                checks['GitHub_HTTPS']='WARN:optional_unconfigured'
            for n in ('Domovoy.Bot','Domovoy.AutoUpdate','Domovoy.DailyBackup'):
                check(n,lambda n=n:self.task('Query',n))
            for name in ('logs','data','backups'):
                def writable(name=name):
                    with tempfile.TemporaryFile(dir=self.shared/name) as f: f.write(b'test')
                check('writable_'+name,writable)
            backups=list((self.shared/'backups').glob('*/backup.json'))
            checks['backup_freshness']='PASS' if backups and time.time()-max(x.stat().st_mtime for x in backups)<36*3600 else 'WARN'
            checks['docling']='PASS' if (self.shared/'docling/Scripts/python.exe').exists() else 'WARN:optional_absent'
            result['checks']=checks
        return result


def main():
    p=argparse.ArgumentParser(); p.add_argument('--root',required=True)
    p.add_argument('command',choices=['run','update','install','check-update','start','stop','restart','status','check','backup','rollback','configure','collect','restore','restore-offline','retry-update'])
    p.add_argument('--backup')
    a=p.parse_args(); e=Engine(a.root); e.layout()
    try:
        if a.command=='run': e.launch(); return 0
        if a.command in {'status','check','collect'}:
            result=e.status(a.command!='status')
            if a.command=='collect':
                dest=e.shared/'logs'/('diagnostics_'+time.strftime('%Y%m%d_%H%M%S')+'.txt')
                atomic_bytes(dest,json.dumps(result,ensure_ascii=False,indent=2).encode()); print(dest)
            else: print(json.dumps(result,ensure_ascii=False,indent=2))
            return int(any(v.startswith('FAIL') for v in result.get('checks',{}).values()))
        with Lock(e.root/'locks/maintenance.lock'):
            if a.command=='check-update': print(json.dumps(e.discover())); return 0
            if a.command=='retry-update':
                if input('Повторить проверку ранее отклонённых версий? Введите RETRY: ')!='RETRY': raise Failure('CANCELLED')
                atomic_json(e.state/'failed.json',{})
                e.update()
            elif a.command in {'update','install'}: e.update(configure=a.command=='install')
            elif a.command=='backup': print(e.snapshot()); e.prune()
            elif a.command=='stop': e.stop()
            elif a.command=='start':
                e.recover(); e.start(); e.healthy(e.active())
            elif a.command=='restart':
                e.recover(); e.stop(); e.start(); e.healthy(e.active())
            elif a.command=='rollback': e.recover(); e.rollback()
            elif a.command=='configure':
                e.recover()
                tx={'old':e.active(),'new':e.active(),'backup':None,'phase':'prepared'}
                atomic_json(e.journal,tx)
                try:
                    e.stop(); tx['backup']=e.snapshot(); e.write_phase(tx,'backed_up')
                    e.ops(e.active(),'configure',interactive=True)
                    e.write_phase(tx,'starting'); e.start(); e.healthy(e.active()); e.journal.unlink()
                except Exception:
                    e.recover(); raise
            elif a.command in {'restore','restore-offline'}:
                # Restore only own backup sets, never arbitrary ZIP extraction into shared.
                source=within(e.shared/'backups',e.root/(a.backup or ''))
                if input('Восстановить базу и конфигурацию из резервной копии? Введите RESTORE: ')!='RESTORE': raise Failure('CANCELLED')
                e.recover(); e.stop(); rescue=e.snapshot()
                tx={'old':e.active(),'new':e.active(),'backup':rescue,'phase':'backed_up'}
                atomic_json(e.journal,tx)
                try:
                    e.restore_snapshot(str(source.relative_to(e.root))); e.ops(e.active(),'migrate')
                    if a.command=='restore-offline':
                        e.ops(e.active(),'offline-health'); e.journal.unlink()
                        print('RESTORE_OFFLINE=PASS; BOT_STOPPED')
                    else:
                        e.write_phase(tx,'starting'); e.start(); e.healthy(e.active()); e.journal.unlink()
                except Exception:
                    if a.command=='restore-offline':
                        e.stop(); e.restore_snapshot(rescue)
                        e.ops(e.active(),'offline-health'); e.journal.unlink()
                    else: e.recover()
                    raise
        return 0
    except Exception as exc:
        e.event('OPERATION_FAIL_'+(str(exc) if isinstance(exc,Failure) else type(exc).__name__))
        return 1


if __name__=='__main__': sys.exit(main())
