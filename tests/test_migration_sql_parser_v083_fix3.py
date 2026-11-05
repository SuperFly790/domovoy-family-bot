"""Regression: SQL comments/strings containing semicolons must not break migrations.
These tests execute the actual `statements` function extracted from production AST
and the actual embedded schema strings, without requiring aiogram or aiosqlite.
"""
from __future__ import annotations

import ast
import asyncio
from pathlib import Path
import sqlite3
import unittest

ROOT = Path(__file__).resolve().parents[1]


def _load_statements():
    tree = ast.parse((ROOT / 'app/migrations.py').read_text(encoding='utf-8'))
    node = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'statements')
    scope = {'sqlite3': sqlite3}
    exec(compile(ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[])), str(ROOT / 'app/migrations.py'), 'exec'), scope)
    return scope['statements']


def _schema_from(filename: str, symbol: str):
    tree = ast.parse((ROOT / 'app' / filename).read_text(encoding='utf-8'))
    return next(ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == symbol for t in n.targets))


class _AsyncSqlite:
    def __init__(self, connection):
        self.connection = connection
        self.commands = []

    async def execute(self, statement):
        self.commands.append(statement)
        self.connection.execute(statement)


class MigrationSqlParserTests(unittest.TestCase):
    def test_full_base_and_notification_schema(self):
        db = sqlite3.connect(':memory:')
        try:
            async_db = _AsyncSqlite(db)
            async def run():
                await _load_statements()(async_db, _schema_from('db.py', 'SCHEMA'))
                await _load_statements()(async_db, _schema_from('notifications.py', 'NOTIFICATION_SCHEMA'))
            asyncio.run(run())
            assert db.execute("SELECT name FROM sqlite_master WHERE name='notification_change_cursors'").fetchone()
            assert db.execute("SELECT name FROM sqlite_master WHERE name='notification_deliveries'").fetchone()
        finally:
            db.close()

    def test_semicolons_in_line_comments_and_quoted_strings(self):
        db = sqlite3.connect(':memory:')
        try:
            async_db = _AsyncSqlite(db)
            sql = """-- comment contains ; here
CREATE TABLE test_items (value TEXT DEFAULT 'hello; world');
-- next; comment
INSERT INTO test_items(value) VALUES ('one;two');
"""
            asyncio.run(_load_statements()(async_db, sql))
            self.assertEqual(db.execute('SELECT value FROM test_items').fetchone()[0], 'one;two')
            self.assertEqual(len(async_db.commands), 2)
        finally:
            db.close()

    def test_incomplete_tail_fails(self):
        db = sqlite3.connect(':memory:')
        try:
            with self.assertRaisesRegex(ValueError, 'INCOMPLETE_SCHEMA_STATEMENT'):
                asyncio.run(_load_statements()(_AsyncSqlite(db), 'CREATE TABLE unfinished (value INTEGER'))
        finally:
            db.close()


if __name__ == '__main__':
    unittest.main()
