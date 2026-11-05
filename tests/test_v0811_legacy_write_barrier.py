"""Regression gates: the legacy calendar write surface cannot bypass AI two-consent.

Intentionally extract the real async functions without loading Telegram or a DB,
so this security check also runs in minimal offline CI environments.
"""
import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]


def function_source(path, fn):
    source = (ROOT / path).read_text(encoding='utf-8')
    node = next((n for n in ast.parse(source).body
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == fn), None)
    if node is None:
        raise AssertionError(f'Missing function: {path}:{fn}')
    return ast.unparse(node)


class LegacyWriteBarrierTests(unittest.IsolatedAsyncioTestCase):
    async def test_manual_writer_denies_before_db_connection_when_enabled(self):
        ns = {'get_settings': lambda: SimpleNamespace(ai_edit_v0811_enabled=True)}
        exec('from __future__ import annotations\n' + function_source('app/db.py','apply_manual_edit_atomic'), ns)
        with self.assertRaisesRegex(PermissionError, 'LEGACY_MANUAL_WRITE_BLOCKED'):
            await ns['apply_manual_edit_atomic'](1, chat_id=1, user_id=2)

    async def test_proposal_writer_denies_before_db_connection_when_enabled(self):
        ns = {'get_settings': lambda: SimpleNamespace(ai_edit_v0811_enabled=True)}
        exec('from __future__ import annotations\n' + function_source('app/domain.py','apply_proposal_atomic'), ns)
        with self.assertRaisesRegex(PermissionError, 'LEGACY_PROPOSAL_WRITE_BLOCKED'):
            await ns['apply_proposal_atomic'](1, 2)

    async def test_legacy_writers_are_not_blocked_when_feature_disabled(self):
        class ConnectionReached(Exception):
            pass
        def connection():
            raise ConnectionReached()
        ns = {'get_settings': lambda: SimpleNamespace(ai_edit_v0811_enabled=False),
              'connection': connection}
        exec('from __future__ import annotations\n' + function_source('app/db.py','apply_manual_edit_atomic'), ns)
        exec('from __future__ import annotations\n' + function_source('app/domain.py','apply_proposal_atomic'), ns)
        with self.assertRaises(ConnectionReached):
            await ns['apply_manual_edit_atomic'](1, chat_id=1, user_id=2)
        with self.assertRaises(ConnectionReached):
            await ns['apply_proposal_atomic'](1, 2)

    def test_manual_callback_blocks_apply_and_delete(self):
        source=function_source('app/main.py','manual_edit_callback')
        self.assertIn('settings.ai_edit_v0811_enabled',source)
        self.assertIn("parts[1] in {'apply', 'del'}", source)
        self.assertLess(source.index('parts[1] in'),source.index('apply_manual_edit_atomic('))

    def test_proposal_callback_blocks_confirm(self):
        source=function_source('app/main.py','proposal_callback')
        self.assertIn("settings.ai_edit_v0811_enabled and action == 'confirm'",source)
        self.assertLess(source.index('settings.ai_edit_v0811_enabled'),source.index('apply_proposal_atomic('))

    def test_default_flag_off_and_new_pipeline_separate(self):
        settings=(ROOT/'app/config.py').read_text(encoding='utf-8')
        self.assertIn('ai_edit_v0811_enabled: bool = Field(default=False',settings)
        new=function_source('app/main.py','ai_edit_callback')
        self.assertIn('ai_edit.approve(',new)
        self.assertNotIn('apply_proposal_atomic(',new)
        self.assertNotIn('apply_manual_edit_atomic(',new)
