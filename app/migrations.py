"""Schema 1 = imported TEST5 schema; 2 = bounded legacy digest retries.
All DDL is executed inside one explicit transaction, never executescript.
"""
import sqlite3

from .db import SCHEMA, _migrate_schema, connection
SCHEMA_VERSION = 4


async def statements(db, sql):
    """Execute DDL in the caller's transaction without breaking SQL comments.

    `split(';')` is incorrect: semicolons in -- comments and SQL strings
    are not statement delimiters. `executescript` is also unsuitable here
    because it may commit the surrounding explicit migration transaction.
    """
    buffer = []
    for char in sql:
        buffer.append(char)
        if char == ';' and sqlite3.complete_statement(''.join(buffer)):
            statement = ''.join(buffer)
            await db.execute(statement)
            buffer.clear()
    tail = ''.join(buffer)
    if any(line.strip() and not line.lstrip().startswith('--') for line in tail.splitlines()):
        raise ValueError('INCOMPLETE_SCHEMA_STATEMENT')


async def migrate():
    from .notifications import NOTIFICATION_SCHEMA
    async with connection() as db:
        try:
            await db.execute('BEGIN IMMEDIATE')
            await db.execute('CREATE TABLE IF NOT EXISTS schema_version(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)')
            row = await (await db.execute('SELECT COALESCE(MAX(version),0) FROM schema_version')).fetchone()
            version = int(row[0])
            if version > SCHEMA_VERSION:
                raise RuntimeError('SCHEMA_NEWER_THAN_CODE')
            if version < 1:
                await statements(db, SCHEMA)
                await _migrate_schema(db)
                await statements(db, NOTIFICATION_SCHEMA)
                cols = {r['name'] for r in await (await db.execute('PRAGMA table_info(notification_deliveries)')).fetchall()}
                if 'attempt_count' not in cols:
                    await db.execute('ALTER TABLE notification_deliveries ADD COLUMN attempt_count INTEGER NOT NULL DEFAULT 0')
                await db.execute('INSERT INTO schema_version(version) VALUES(1)')
            if version < 2:
                await db.execute('ALTER TABLE digest_log ADD COLUMN attempt_count INTEGER NOT NULL DEFAULT 0')
                await db.execute('INSERT INTO schema_version(version) VALUES(2)')
            if version < 3:
                count = (await (await db.execute('SELECT COUNT(*) FROM people')).fetchone())[0]
                if count:
                    raise RuntimeError('CLEAN_INSTALL_REQUIRED: legacy people must not be imported')
                await db.execute('ALTER TABLE people ADD COLUMN name_key TEXT')
                await db.execute('ALTER TABLE people ADD COLUMN revision INTEGER NOT NULL DEFAULT 0')
                await db.execute('ALTER TABLE people ADD COLUMN updated_at TEXT')
                await db.execute('CREATE UNIQUE INDEX people_name_key ON people(name_key)')
                await db.execute('CREATE TABLE person_aliases(alias_key TEXT PRIMARY KEY, alias TEXT NOT NULL, person_id INTEGER NOT NULL REFERENCES people(id))')
                await db.execute("CREATE TABLE family_actions(token TEXT PRIMARY KEY, actor INTEGER NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
                await db.execute('INSERT INTO schema_version(version) VALUES(3)')
            if version < 4:
                await db.execute("""CREATE TABLE IF NOT EXISTS ai_edit_sessions (
                  id TEXT PRIMARY KEY,
                  chat_id INTEGER NOT NULL,
                  user_id INTEGER NOT NULL,
                  stage TEXT NOT NULL,
                  revision INTEGER NOT NULL,
                  nonce_hash TEXT NOT NULL,
                  expires_at TEXT NOT NULL,
                  request_sha256 TEXT NOT NULL,
                  meaning_json TEXT NOT NULL,
                  preview_json TEXT,
                  preview_fingerprint TEXT,
                  preview_render_hash TEXT,
                  commit_result_json TEXT,
                  committed_at TEXT,
                  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )""")
                await db.execute('CREATE INDEX IF NOT EXISTS idx_aied_owner_stage ON ai_edit_sessions(chat_id,user_id,stage)')
                audit_columns = {r['name'] for r in await (await db.execute('PRAGMA table_info(audit_log)')).fetchall()}
                if 'edit_session_id' not in audit_columns:
                    await db.execute('ALTER TABLE audit_log ADD COLUMN edit_session_id TEXT')
                await db.execute('CREATE UNIQUE INDEX IF NOT EXISTS idx_aied_audit_once ON audit_log(edit_session_id) WHERE edit_session_id IS NOT NULL')
                await db.execute('INSERT INTO schema_version(version) VALUES(4)')
            await db.commit()
        except BaseException:
            await db.rollback()
            raise
