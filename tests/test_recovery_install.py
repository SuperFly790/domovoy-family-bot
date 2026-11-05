"""Journaled STT settings activation: stdlib-only deployment regression tests."""
from __future__ import annotations
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from deploy.engine import Engine, Failure
from deploy.common import atomic_json

OLD = {'id':'v0.4.0_abcdef123456','version':'0.4.0','commit':'abcdef123456'*3+'abcd'}
NEW = {'id':'v0.7.1_123456abcdef','version':'0.7.1','commit':'123456abcdef'*3+'abcd'}

class RecoveryInstallerTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.e = Engine(Path(self.temp.name)/'Domovoy')
        self.e.layout()
        atomic_json(self.e.pointer,OLD)
        (self.e.shared/'.env').write_text('BOT_TOKEN="private-secret"\nAI_PROVIDER="deepseek"\nSTT_ENABLED="false"\n',encoding='utf-8')
        self.patch={'STT_ENABLED':'true','STT_PYTHON':'C:/STT/python.exe','STT_MODEL_DIR':'C:/STT/models'}
    def test_patch_preserves_secrets_and_unrelated_settings(self):
        self.e.patch_env_settings(self.patch)
        t=(self.e.shared/'.env').read_text(encoding='utf-8')
        self.assertIn('BOT_TOKEN="private-secret"',t)
        self.assertIn('AI_PROVIDER="deepseek"',t)
        self.assertEqual(t.count('STT_ENABLED='),1)
        self.assertIn('STT_ENABLED="true"',t)
    def test_failed_start_automatically_restores_old_env_and_release(self):
        def health(item):
            if item['id']==NEW['id']:raise Failure('SIMULATED_START_FAILURE')
        with patch.object(self.e,'stop',return_value=None),patch.object(self.e,'start',return_value=None),\
             patch.object(self.e,'healthy',side_effect=health),patch.object(self.e,'ops',return_value=''),\
             patch.object(self.e,'prune',return_value=None):
            with self.assertRaises(Failure):
                self.e.cutover(NEW,config_updates=self.patch)
        self.assertEqual(self.e.active()['id'],OLD['id'])
        t=(self.e.shared/'.env').read_text(encoding='utf-8')
        self.assertIn('STT_ENABLED="false"',t)
        self.assertNotIn('STT_PYTHON',t)
        self.assertNotIn('STT_MODEL_DIR',t)
        self.assertFalse(self.e.journal.exists())
    def test_success_activates_patch_before_start(self):
        checks=[]
        def start():
            t=(self.e.shared/'.env').read_text(encoding='utf-8')
            checks.append(('STT_ENABLED="true"' in t,self.e.active()['id']==NEW['id']))
        with patch.object(self.e,'stop',return_value=None),patch.object(self.e,'start',side_effect=start),\
             patch.object(self.e,'healthy',return_value=None),patch.object(self.e,'ops',return_value=''),\
             patch.object(self.e,'prune',return_value=None):
            self.e.cutover(NEW,config_updates=self.patch)
        self.assertEqual(checks,[(True,True)])
        self.assertFalse(self.e.journal.exists())
        self.assertIn('BOT_TOKEN="private-secret"',(self.e.shared/'.env').read_text(encoding='utf-8'))

if __name__=='__main__':unittest.main()
