import contextlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from deploy.common import Lock, atomic_json, backup_sqlite, read_json, within
from deploy.engine import Engine, Failure

OLD={'id':'v1.0.0_'+'a'*12,'version':'1.0.0','commit':'a'*40,'tag':'stable/v1.0.0'}
NEW={'id':'v1.0.1_'+'b'*12,'version':'1.0.1','commit':'b'*40,'tag':'stable/v1.0.1'}


class FakeEngine(Engine):
    """Real journals/snapshots/SQLite; only external processes/network substituted."""
    def __init__(self,root):
        super().__init__(root);self.running=True;self.bad_health=False;self.bad_migration=False;self.bad_stage=False
        self.events=[];self.stages=0
    def event(self,code): self.events.append(code)
    def stop(self): self.running=False
    def start(self): self.running=True
    def healthy(self,item):
        if self.bad_health and item==NEW: raise Failure('crash')
        assert self.running
    def ops(self,item,command,db=None,interactive=False):
        if command=='migrate':
            with contextlib.closing(sqlite3.connect(db or self.db)) as conn:
                conn.execute('UPDATE sample SET value=?',(item['version'],));conn.commit()
            if self.bad_migration: raise Failure('migration fault after write')
    def stage(self,item):
        self.stages+=1
        if self.bad_stage: raise Failure('dependencies failed')
    def discover(self):
        if NEW['commit'] in read_json(self.state/'failed.json',{}): return None
        return NEW
    def prune(self): self.events.append('prune')


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.e=FakeEngine(self.tmp.name);self.e.layout()
        atomic_json(self.e.pointer,OLD)
        (self.e.shared/'.env').write_text('private-test-configuration')
        with contextlib.closing(sqlite3.connect(self.e.db)) as db:
            db.execute('CREATE TABLE sample(value TEXT)');db.execute('INSERT INTO sample VALUES(?)',('1.0.0',));db.commit()
    def value(self):
        with contextlib.closing(sqlite3.connect(self.e.db)) as db:return db.execute('SELECT value FROM sample').fetchone()[0]
    def test_successful_update(self):
        self.e.update();self.assertEqual(self.e.active(),NEW);self.assertEqual(self.value(),'1.0.1');self.assertFalse(self.e.journal.exists())
    def test_required_crash_rollback_scenario(self):
        self.e.bad_health=True
        with self.assertRaises(Failure):self.e.update()
        self.assertEqual(self.e.active(),OLD);self.assertEqual(self.value(),'1.0.0');self.assertTrue(self.e.running)
        self.assertEqual(read_json(self.e.state/'update_state.json')['status'],'ROLLED_BACK')
        self.e.update();self.assertEqual(self.e.stages,1)
    def test_migration_failure_restores_even_partial_write(self):
        self.e.bad_migration=True
        with self.assertRaises(Failure):self.e.cutover(NEW)
        self.assertEqual(self.value(),'1.0.0');self.assertEqual(self.e.active(),OLD)
    def test_stage_failure_never_stops_live(self):
        self.e.bad_stage=True
        with self.assertRaises(Failure):self.e.update()
        self.assertTrue(self.e.running);self.assertEqual(self.value(),'1.0.0');self.assertFalse(self.e.journal.exists())
    def test_trial_migration_uses_copy(self):
        self.e.trial(NEW);self.assertEqual(self.value(),'1.0.0')
    def test_power_failure_after_pointer_switch(self):
        b=self.e.snapshot()
        atomic_json(self.e.journal,{'old':OLD,'new':NEW,'backup':b,'phase':'starting'})
        self.e.ops(NEW,'migrate');atomic_json(self.e.pointer,NEW)
        self.e.recover();self.assertEqual(self.value(),'1.0.0');self.assertEqual(self.e.active(),OLD)
    def test_power_failure_before_snapshot(self):
        atomic_json(self.e.journal,{'old':OLD,'new':NEW,'backup':None,'phase':'prepared'})
        self.e.recover();self.assertEqual(self.value(),'1.0.0');self.assertTrue(self.e.running)
    def test_fresh_install_failure_leaves_no_active(self):
        self.e.pointer.unlink();self.e.db.unlink();self.e.bad_health=True
        # fake migration needs sample table: mock initializer only for this scenario.
        self.e.ops=lambda *args,**kwargs: None
        with self.assertRaises(Failure):self.e.cutover(NEW)
        self.assertIsNone(self.e.active());self.assertFalse(self.e.db.exists())
    def test_failed_rollback_keeps_journal_for_retry(self):
        self.e.bad_health=True
        self.e.healthy=lambda item: (_ for _ in ()).throw(Failure('all unhealthy'))
        with self.assertRaises(Failure):self.e.cutover(NEW)
        self.assertTrue(self.e.journal.exists());self.assertEqual(self.value(),'1.0.0')
    def test_backup_keeps_configuration(self):
        b=self.e.snapshot();(self.e.shared/'.env').write_text('changed')
        self.e.restore_snapshot(b);self.assertEqual((self.e.shared/'.env').read_text(),'private-test-configuration')
    def test_atomic_file_no_stale_tmp_collision(self):
        path=self.e.state/'x.json';path.with_suffix('.tmp').write_text('stale')
        atomic_json(path,{'ok':True});self.assertEqual(read_json(path),{'ok':True})
    def test_lock_exclusive_and_released(self):
        p=self.e.root/'locks/test'
        with Lock(p):
            with self.assertRaises(RuntimeError):
                with Lock(p):pass
        with Lock(p):pass
    def test_path_escape_blocked(self):
        with self.assertRaises(ValueError):within(self.e.root,self.e.root/'../outside')
    def test_online_wal_backup_includes_committed_data(self):
        with contextlib.closing(sqlite3.connect(self.e.db)) as db:
            db.execute('PRAGMA journal_mode=WAL');db.execute("UPDATE sample SET value='wal'");db.commit()
            dest=self.e.root/'copy.db';backup_sqlite(self.e.db,dest)
            with contextlib.closing(sqlite3.connect(dest)) as copy:self.assertEqual(copy.execute('SELECT value FROM sample').fetchone()[0],'wal')
    def test_offline_github_never_stops(self):
        self.e.discover=lambda:(_ for _ in ()).throw(Failure('offline'))
        with self.assertRaises(Failure):self.e.update()
        self.assertTrue(self.e.running);self.assertEqual(self.e.active(),OLD)
    def test_semver_discovery_ignores_main_and_candidate_tags(self):
        self.e.git=lambda *a:'a'*40+'\trefs/tags/v5.0.0\n'+'b'*40+'\trefs/tags/stable/v1.0.1\n'+'c'*40+'\trefs/tags/stable/v1.0.1^{}\n'
        result=Engine.discover(self.e);self.assertEqual(result['commit'],'c'*40)
    def test_no_downgrade(self):
        self.e.git=lambda *a:'a'*40+'\trefs/tags/stable/v1.0.0\n'
        self.assertIsNone(Engine.discover(self.e))
    def test_git_is_public_https_without_private_ssh(self):
        with patch('deploy.engine.run', return_value='ok') as transport:
            self.e.config['git'] = 'git'
            self.assertEqual(self.e.git('ls-remote','https://github.com/example/public.git'), 'ok')
            self.assertEqual(transport.call_args.args[0][0], 'git')
            self.assertIn('GIT_CONFIG_NOSYSTEM', transport.call_args.kwargs['env'])
            self.assertNotIn('GIT_SSH_COMMAND', transport.call_args.kwargs['env'])
    def test_low_disk_fails_before_fetch(self):
        with patch('deploy.engine.shutil.disk_usage',return_value=type('Disk',(),{'free':1})()):
            with self.assertRaisesRegex(Failure,'DISK_FREE'):Engine.stage(self.e,NEW)

    def test_config_file_keys_not_overridden_by_shell(self):
        (self.e.shared/'.env').write_text('DEEPSEEK_MODEL="chosen"\n')
        with patch.dict(os.environ,{'DEEPSEEK_MODEL':'wrong','BOT_TOKEN':'wrong'}):
            env=self.e.env()
        self.assertNotIn('DEEPSEEK_MODEL',env);self.assertNotIn('BOT_TOKEN',env)
        self.assertEqual(env['DATABASE_PATH'],str(self.e.db))
