import ast
from pathlib import Path
import unittest
from deploy.engine import REPOSITORY

ROOT=Path(__file__).resolve().parents[1]

class PublicSecurityContracts(unittest.TestCase):
    def test_public_version_is_consistent(self):
        self.assertEqual((ROOT/'VERSION').read_text().strip(),'0.1.0')
        tree=ast.parse((ROOT/'app/__init__.py').read_text())
        self.assertEqual(tree.body[0].value.value,'0.1.0')

    def test_no_ssh_deploy_key_bootstrap(self):
        engine=(ROOT/'deploy/engine.py').read_text()
        bootstrap=(ROOT/'deploy/bootstrap.py').read_text()
        self.assertTrue(REPOSITORY.startswith('https://github.com/'))
        self.assertNotIn('GIT_SSH_COMMAND',engine)
        self.assertNotIn('ssh-keygen.exe',bootstrap)
        self.assertIn('protocol.ssh.allow=never',engine)

    def test_docling_secrets_are_not_inherited(self):
        code=(ROOT/'app/docling_bridge.py').read_text()
        self.assertNotIn('os.environ.copy()',code)
        self.assertIn('allowed_env',code)
        self.assertNotIn('error=tail',code)

    def test_cancel_authorized_inside_transaction(self):
        code=(ROOT/'app/db.py').read_text()
        block=code.split('async def cancel_proposal_atomic(',1)[1].split('async def insert_audit_tx(',1)[0]
        self.assertIn('BEGIN IMMEDIATE',block)
        self.assertIn('proposal_action_allowed(',block)
        self.assertIn('SELECT requester_user_id FROM proposals',block)
        self.assertIn('requester_user_id=? OR ?=1',block)

    def test_safe_public_defaults(self):
        env=(ROOT/'.env.example').read_text()
        for line in ('AI_PROVIDER=off','FAMILY_EQUAL_ACCESS=false','CLOUD_AI_CONSENT=false',
                     'AI_SEND_RECENT_HISTORY=false','DOCLING_ENABLED=false'):
            self.assertIn(line,env)
        ps=(ROOT/'REGISTER_AUTOSTART_WINDOWS.ps1').read_text()
        self.assertIn('-not $EnableAutoUpdate',ps)
