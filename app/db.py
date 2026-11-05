from __future__ import annotations

import json
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from typing import Any

import aiosqlite

from .config import get_settings


SCHEMA = r"""
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
  telegram_user_id INTEGER PRIMARY KEY,
  display_name TEXT,
  role TEXT NOT NULL DEFAULT 'adult' CHECK(role IN ('owner','adult','child')),
  active INTEGER NOT NULL DEFAULT 1,
  digest_enabled INTEGER NOT NULL DEFAULT 1,
  person_id INTEGER REFERENCES people(id),
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS people (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE COLLATE NOCASE,
  kind TEXT NOT NULL DEFAULT 'person',
  active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);


CREATE TABLE IF NOT EXISTS categories (
  category_key TEXT PRIMARY KEY,
  display_name TEXT NOT NULL UNIQUE COLLATE NOCASE,
  is_system INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS category_aliases (
  alias TEXT PRIMARY KEY COLLATE NOCASE,
  category_key TEXT NOT NULL REFERENCES categories(category_key) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS schedule_templates (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  person_id INTEGER REFERENCES people(id),
  category TEXT NOT NULL,
  title TEXT NOT NULL,
  weekday INTEGER NOT NULL CHECK(weekday BETWEEN 0 AND 6),
  week_parity TEXT NOT NULL DEFAULT 'all' CHECK(week_parity IN ('all','even','odd')),
  start_time TEXT,
  end_time TEXT,
  sequence_no INTEGER,
  valid_from TEXT,
  valid_until TEXT,
  timezone TEXT NOT NULL,
  suspend_on_school_holiday INTEGER NOT NULL DEFAULT 0,
  active INTEGER NOT NULL DEFAULT 1,
  source TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS overrides (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  template_id INTEGER NOT NULL REFERENCES schedule_templates(id),
  original_date TEXT NOT NULL,
  action TEXT NOT NULL CHECK(action IN ('cancel','move','modify')),
  new_date TEXT,
  new_start_time TEXT,
  new_end_time TEXT,
  title_override TEXT,
  source TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(template_id, original_date)
);

CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  person_id INTEGER REFERENCES people(id),
  category TEXT NOT NULL,
  title TEXT NOT NULL,
  event_date TEXT NOT NULL,
  end_date TEXT,
  start_time TEXT,
  end_time TEXT,
  sequence_no INTEGER,
  timezone TEXT NOT NULL,
  location TEXT,
  notes TEXT,
  status TEXT NOT NULL DEFAULT 'active',
  source TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  deleted_at TEXT
);

CREATE TABLE IF NOT EXISTS holiday_periods (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  start_date TEXT NOT NULL,
  end_date TEXT NOT NULL,
  scope TEXT NOT NULL DEFAULT 'school',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS inbox (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  telegram_message_id INTEGER NOT NULL,
  telegram_chat_id INTEGER NOT NULL,
  telegram_user_id INTEGER NOT NULL,
  content_hash TEXT NOT NULL,
  raw_text TEXT,
  attachment_path TEXT,
  status TEXT NOT NULL DEFAULT 'received',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(telegram_chat_id, telegram_message_id)
);

CREATE TABLE IF NOT EXISTS proposals (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  requester_user_id INTEGER NOT NULL,
  inbox_id INTEGER REFERENCES inbox(id),
  source_text TEXT,
  payload_json TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','applied','cancelled')),
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  confirmed_by INTEGER,
  confirmed_at TEXT
);

CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  actor_user_id INTEGER,
  action TEXT NOT NULL,
  entity_type TEXT NOT NULL,
  entity_id INTEGER,
  before_json TEXT,
  after_json TEXT,
  source_proposal_id INTEGER,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS digest_log (
  digest_date TEXT NOT NULL,
  recipient_user_id INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'sending' CHECK(status IN ('sending','sent','failed')),
  attempted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  sent_at TEXT,
  last_error TEXT,
  PRIMARY KEY(digest_date, recipient_user_id)
);

CREATE TABLE IF NOT EXISTS conversation_state (
  chat_id INTEGER NOT NULL,
  user_id INTEGER NOT NULL,
  last_person TEXT,
  last_date_context TEXT,
  last_topic TEXT,
  last_category TEXT,
  draft_json TEXT,
  explicit_context_json TEXT,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY(chat_id, user_id)
);


CREATE TABLE IF NOT EXISTS runtime_settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  updated_by INTEGER,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS import_commits (
  file_sha256 TEXT PRIMARY KEY,
  proposal_id INTEGER NOT NULL REFERENCES proposals(id),
  inbox_id INTEGER REFERENCES inbox(id),
  committed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS ai_usage (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  provider TEXT NOT NULL,
  model TEXT NOT NULL,
  purpose TEXT NOT NULL,
  input_tokens INTEGER NOT NULL DEFAULT 0,
  output_tokens INTEGER NOT NULL DEFAULT 0,
  cache_hit_tokens INTEGER NOT NULL DEFAULT 0,
  cache_miss_tokens INTEGER NOT NULL DEFAULT 0,
  image_count INTEGER NOT NULL DEFAULT 0,
  latency_ms INTEGER,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_events_date ON events(event_date, person_id);
CREATE INDEX IF NOT EXISTS idx_templates_weekday ON schedule_templates(weekday, person_id);
CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_log(created_at);
CREATE INDEX IF NOT EXISTS idx_audit_action_created ON audit_log(action, created_at);


CREATE TABLE IF NOT EXISTS wizard_sessions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL CHECK(kind IN ('import','clear')),
  chat_id INTEGER NOT NULL,
  user_id INTEGER NOT NULL,
  status TEXT NOT NULL,
  inbox_id INTEGER REFERENCES inbox(id),
  file_path TEXT,
  file_sha256 TEXT,
  instruction TEXT,
  person_id INTEGER REFERENCES people(id),
  category_key TEXT,
  payload_json TEXT,
  proposal_id INTEGER REFERENCES proposals(id),
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  expires_at TEXT NOT NULL DEFAULT (datetime('now','+60 minutes'))
);

CREATE INDEX IF NOT EXISTS idx_wizard_owner_status
ON wizard_sessions(chat_id,user_id,status);


CREATE TABLE IF NOT EXISTS manual_edit_sessions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  chat_id INTEGER NOT NULL,
  user_id INTEGER NOT NULL,
  person_id INTEGER REFERENCES people(id),
  target_type TEXT NOT NULL CHECK(target_type IN ('event','template')),
  target_id INTEGER NOT NULL,
  target_date TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'open',
  pending_field TEXT,
  pending_json TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  expires_at TEXT NOT NULL DEFAULT (datetime('now','+60 minutes'))
);

CREATE INDEX IF NOT EXISTS idx_manual_edit_owner_status
ON manual_edit_sessions(chat_id,user_id,status);

CREATE INDEX IF NOT EXISTS idx_ai_usage_created ON ai_usage(created_at);
CREATE INDEX IF NOT EXISTS idx_ai_usage_purpose_created ON ai_usage(purpose, created_at);
"""


async def connect() -> aiosqlite.Connection:
    db = await aiosqlite.connect(get_settings().database_path)
    db.row_factory = aiosqlite.Row
    await db.execute("PRAGMA journal_mode=WAL;")
    await db.execute("PRAGMA foreign_keys=ON;")
    await db.execute("PRAGMA busy_timeout=5000;")
    return db


@asynccontextmanager
async def connection():
    """Open one configured aiosqlite connection and close it exactly once."""
    db = await connect()
    try:
        yield db
    finally:
        await db.close()


async def recent_user_messages(chat_id: int, user_id: int, current_message_id: int,
                               limit: int = 6, minutes: int = 30) -> list[str]:
    """Short same-chat, same-sender history. Never draw context from another family user."""
    n = max(1, min(6, int(limit)))
    ttl = max(1, min(120, int(minutes)))
    async with connection() as db:
        rows = await (await db.execute(
            "SELECT raw_text FROM inbox WHERE telegram_chat_id=? AND telegram_user_id=? "
            "AND telegram_message_id<>? AND created_at>=datetime('now',?) "
            "AND raw_text IS NOT NULL ORDER BY id DESC LIMIT ?",
            (chat_id, user_id, current_message_id, f"-{ttl} minutes", n),
        )).fetchall()
    return [str(r['raw_text'])[:500] for r in reversed(rows) if r['raw_text']]


async def _table_columns(db: aiosqlite.Connection, table: str) -> set[str]:
    rows = await (await db.execute(f"PRAGMA table_info({table})")).fetchall()
    return {str(row["name"]) for row in rows}


async def _migrate_schema(db: aiosqlite.Connection) -> None:
    # Small forward-only migrations so an old v0.1 test database can be reused.
    user_cols = await _table_columns(db, "users")
    if "person_id" not in user_cols:
        await db.execute("ALTER TABLE users ADD COLUMN person_id INTEGER REFERENCES people(id)")

    template_cols = await _table_columns(db, "schedule_templates")
    if "week_parity" not in template_cols:
        await db.execute("ALTER TABLE schedule_templates ADD COLUMN week_parity TEXT NOT NULL DEFAULT 'all'")
    if "sequence_no" not in template_cols:
        await db.execute("ALTER TABLE schedule_templates ADD COLUMN sequence_no INTEGER")

    event_cols = await _table_columns(db, "events")
    if "sequence_no" not in event_cols:
        await db.execute("ALTER TABLE events ADD COLUMN sequence_no INTEGER")

    if "category_key" not in event_cols:
        await db.execute("ALTER TABLE events ADD COLUMN category_key TEXT")
    if "closed_by" not in event_cols:
        await db.execute("ALTER TABLE events ADD COLUMN closed_by INTEGER")

    if "category_key" not in template_cols:
        await db.execute("ALTER TABLE schedule_templates ADD COLUMN category_key TEXT")
    if "closed_by" not in template_cols:
        await db.execute("ALTER TABLE schedule_templates ADD COLUMN closed_by INTEGER")

    override_cols = await _table_columns(db, "overrides")
    if "location_override" not in override_cols:
        await db.execute("ALTER TABLE overrides ADD COLUMN location_override TEXT")
    if "category_override" not in override_cols:
        await db.execute("ALTER TABLE overrides ADD COLUMN category_override TEXT")

    conv_cols = await _table_columns(db, "conversation_state")
    if "draft_json" not in conv_cols:
        await db.execute("ALTER TABLE conversation_state ADD COLUMN draft_json TEXT")
    if "explicit_context_json" not in conv_cols:
        await db.execute("ALTER TABLE conversation_state ADD COLUMN explicit_context_json TEXT")

    digest_cols = await _table_columns(db, "digest_log")
    if "status" not in digest_cols:
        await db.execute("ALTER TABLE digest_log ADD COLUMN status TEXT NOT NULL DEFAULT 'sent'")
    if "attempted_at" not in digest_cols:
        await db.execute("ALTER TABLE digest_log ADD COLUMN attempted_at TEXT")
        await db.execute("UPDATE digest_log SET attempted_at=COALESCE(sent_at,CURRENT_TIMESTAMP) WHERE attempted_at IS NULL")
    if "last_error" not in digest_cols:
        await db.execute("ALTER TABLE digest_log ADD COLUMN last_error TEXT")


async def init_db() -> None:
    from .migrations import migrate
    await migrate()


async def get_runtime_setting(key: str) -> str | None:
    async with connection() as db:
        row = await (await db.execute(
            "SELECT value FROM runtime_settings WHERE key=?", (key,)
        )).fetchone()
    return str(row["value"]) if row else None


async def set_runtime_setting(key: str, value: str, *, updated_by: int | None = None) -> None:
    async with connection() as db:
        before = await (await db.execute("SELECT value FROM runtime_settings WHERE key=?", (key,))).fetchone()
        await db.execute(
            """
            INSERT INTO runtime_settings(key,value,updated_by,updated_at)
            VALUES(?,?,?,CURRENT_TIMESTAMP)
            ON CONFLICT(key) DO UPDATE SET
              value=excluded.value,updated_by=excluded.updated_by,updated_at=CURRENT_TIMESTAMP
            """,
            (key, value, updated_by),
        )
        if updated_by is not None:
            await db.execute(
                """INSERT INTO audit_log(actor_user_id,action,entity_type,before_json,after_json) VALUES(?,?,?,?,?)""",
                (updated_by, "runtime_setting_change", "runtime_setting",
                 json.dumps({"key": key, "value": before["value"] if before else None}, ensure_ascii=False),
                 json.dumps({"key": key, "value": value}, ensure_ascii=False)),
            )
        await db.commit()


async def get_person_bmx_group(person_id_value: int) -> str | None:
    return await get_runtime_setting(f'bmx_group:{int(person_id_value)}')


async def _validate_bmx_group_consent_tx(db: aiosqlite.Connection, proposal_id: int,
                                         actor_user_id: int) -> tuple[int, str]:
    """Bind consent to the newest applied proposal for the selected person.

    All reads happen in BEGIN IMMEDIATE to serialize against a concurrent
    membership decision. An older Telegram keyboard cannot override newer
    consent or the absence of a membership value.
    """
    proposal = await (await db.execute(
        "SELECT requester_user_id,confirmed_by,status,payload_json FROM proposals WHERE id=?",
        (proposal_id,),
    )).fetchone()
    if (not proposal or proposal['status'] != 'applied' or
            int(proposal['confirmed_by'] or 0) != actor_user_id):
        raise PermissionError('BMX_GROUP_PROPOSAL_NOT_CONFIRMED_BY_USER')
    try:
        selection = json.loads(proposal['payload_json']).get('bmx_group_selection') or {}
        pid = int(selection['person_id'])
        group = str(selection['group'])
    except (ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
        raise PermissionError('BMX_GROUP_SELECTION_INVALID') from exc
    if pid <= 0 or group not in {'младшая', 'средняя', 'старшая'}:
        raise PermissionError('BMX_GROUP_SELECTION_INVALID')
    person = await (await db.execute(
        'SELECT id FROM people WHERE id=? AND active=1', (pid,),
    )).fetchone()
    if not person:
        raise ValueError('PERSON_NOT_ACTIVE')

    # Scan only newer applied proposals. We never trust callback-supplied
    # person IDs; each subsequent proposal's validated payload determines the
    # latest eligible membership offer for this person.
    newer = await (await db.execute(
        "SELECT id,payload_json FROM proposals WHERE id>? AND status='applied' ORDER BY id DESC",
        (proposal_id,),
    )).fetchall()
    for row in newer:
        try:
            later = json.loads(row['payload_json']).get('bmx_group_selection') or {}
            if int(later.get('person_id') or 0) == pid:
                raise ValueError('BMX_GROUP_STALE_CONSENT')
        except (TypeError, json.JSONDecodeError):
            # Malformed unrelated legacy payloads do not authorize anything.
            continue

    decision = await (await db.execute(
        """SELECT id FROM audit_log
           WHERE source_proposal_id=? AND entity_type='person' AND entity_id=?
             AND action IN ('set_bmx_group','skip_bmx_group') LIMIT 1""",
        (proposal_id, pid),
    )).fetchone()
    if decision:
        raise ValueError('BMX_GROUP_CONSENT_ALREADY_USED')
    return pid, group


async def set_person_bmx_group(person_id_value: int, group: str, *, actor_user_id: int,
                               proposal_id: int) -> bool:
    """Save explicit, single-use consent, verified against newest proposal."""
    if group not in {'младшая', 'средняя', 'старшая'}:
        raise ValueError('UNKNOWN_BMX_GROUP')
    async with connection() as db:
        try:
            await db.execute('BEGIN IMMEDIATE')
            pid, grounded_group = await _validate_bmx_group_consent_tx(db, proposal_id, actor_user_id)
            if pid != int(person_id_value) or grounded_group != group:
                raise PermissionError('BMX_GROUP_SELECTION_MISMATCH')
            key = f'bmx_group:{pid}'
            prior = await (await db.execute(
                'SELECT value FROM runtime_settings WHERE key=?', (key,),
            )).fetchone()
            if prior:
                # An earlier accepted choice is never overwritten via this UI.
                raise ValueError('BMX_GROUP_ALREADY_SET_USE_EXPLICIT_CHANGE')
            await db.execute(
                'INSERT INTO runtime_settings(key,value,updated_by) VALUES(?,?,?)',
                (key, group, actor_user_id),
            )
            await insert_audit_tx(db, actor_user_id, 'set_bmx_group', 'person', pid,
                                  {'new_group': group}, proposal_id=proposal_id,
                                  before={'old_group': None})
            await db.commit()
            return True
        except Exception:
            await db.rollback()
            raise


async def skip_person_bmx_group(*, actor_user_id: int, proposal_id: int) -> None:
    """One-shot negative consent: later clicking the old Save button fails."""
    async with connection() as db:
        try:
            await db.execute('BEGIN IMMEDIATE')
            pid, group = await _validate_bmx_group_consent_tx(db, proposal_id, actor_user_id)
            await insert_audit_tx(db, actor_user_id, 'skip_bmx_group', 'person', pid,
                                  {'decision': 'only_this_import', 'group': group},
                                  proposal_id=proposal_id)
            await db.commit()
        except Exception:
            await db.rollback()
            raise


async def delete_runtime_setting(key: str, *, updated_by: int | None = None) -> None:
    async with connection() as db:
        before = await (await db.execute("SELECT value FROM runtime_settings WHERE key=?", (key,))).fetchone()
        await db.execute("DELETE FROM runtime_settings WHERE key=?", (key,))
        if updated_by is not None and before:
            await db.execute(
                """INSERT INTO audit_log(actor_user_id,action,entity_type,before_json,after_json) VALUES(?,?,?,?,?)""",
                (updated_by, "runtime_setting_reset", "runtime_setting",
                 json.dumps({"key": key, "value": before["value"]}, ensure_ascii=False),
                 json.dumps({"key": key, "value": None}, ensure_ascii=False)),
            )
        await db.commit()


async def import_commit_for_hash(file_sha256: str) -> dict[str, Any] | None:
    if not file_sha256:
        return None
    async with connection() as db:
        row = await (await db.execute(
            "SELECT * FROM import_commits WHERE file_sha256=?", (file_sha256,)
        )).fetchone()
    return dict(row) if row else None


async def seed_allowed_users() -> None:
    settings = get_settings()
    async with connection() as db:
        # The .env allowlist is the authorization source of truth. Keep DB profiles in sync.
        if settings.allowed_ids:
            placeholders = ",".join("?" for _ in settings.allowed_ids)
            await db.execute(
                f"UPDATE users SET active=0 WHERE telegram_user_id NOT IN ({placeholders})",
                tuple(settings.allowed_ids),
            )
        for uid in settings.allowed_ids:
            role = "owner" if uid == settings.admin_user_id else "adult"
            await db.execute(
                """
                INSERT INTO users(telegram_user_id, role, active)
                VALUES(?,?,1)
                ON CONFLICT(telegram_user_id) DO UPDATE SET
                    active=1,
                    role=CASE WHEN excluded.role='owner' THEN 'owner' ELSE users.role END
                """,
                (uid, role),
            )
        await db.commit()


async def seed_default_people() -> None:
    # A fresh family is intentionally empty; env/boot never creates people.
    return None


async def get_people() -> list[str]:
    async with connection() as db:
        rows = await (await db.execute("SELECT name FROM people WHERE active=1 ORDER BY name")).fetchall()
    return [row["name"] for row in rows]


async def get_people_records() -> list[dict[str, Any]]:
    async with connection() as db:
        rows = await (await db.execute("SELECT id,name,kind FROM people WHERE active=1 ORDER BY name")).fetchall()
    return [dict(row) for row in rows]


async def add_person(name: str, kind: str = "person") -> int:
    from .family import normalize_name
    clean, key = normalize_name(name)
    if kind not in {"person", "child", "adult"}:
        raise ValueError("Invalid person kind")
    async with connection() as db:
        cur = await db.execute("INSERT OR IGNORE INTO people(name, name_key, kind) VALUES(?, ?, ?)", (clean, key, kind))
        await db.commit()
        if cur.lastrowid:
            return int(cur.lastrowid)
        row = await (await db.execute("SELECT id FROM people WHERE name_key=?", (key,))).fetchone()
        return int(row["id"])


async def person_id(name: str | None, db: aiosqlite.Connection | None = None) -> int | None:
    if not name:
        return None
    from .family import normalize_name
    try:
        _, key = normalize_name(name)
    except ValueError:
        return None
    async def find(conn):
        rows = await (await conn.execute('SELECT id FROM people WHERE active=1 AND name_key=? UNION SELECT p.id FROM people p JOIN person_aliases a ON a.person_id=p.id WHERE p.active=1 AND a.alias_key=?', (key,key))).fetchall()
        return int(rows[0][0]) if len(rows)==1 else None
    if db is not None:
        return await find(db)
    async with connection() as own_db:
        return await find(own_db)


async def person_name_by_id(pid: int) -> str | None:
    async with connection() as db:
        row = await (await db.execute("SELECT name FROM people WHERE id=? AND active=1", (pid,))).fetchone()
    return str(row["name"]) if row else None


async def get_user(user_id: int) -> dict[str, Any] | None:
    async with connection() as db:
        row = await (
            await db.execute(
                """
                SELECT u.*, p.name person_name
                FROM users u LEFT JOIN people p ON p.id=u.person_id AND p.active=1
                WHERE u.telegram_user_id=?
                """,
                (user_id,),
            )
        ).fetchone()
    return dict(row) if row else None


async def link_user_to_person(user_id: int, name: str) -> int:
    raise PermissionError("Use owner-confirmed family linking")
    pid = await person_id(name)
    async with connection() as db:
        await db.execute("UPDATE users SET person_id=?, display_name=COALESCE(display_name,?) WHERE telegram_user_id=?", (pid, name, user_id))
        await db.commit()
    return pid


async def insert_inbox(chat_id: int, message_id: int, user_id: int, content_hash: str, raw_text: str | None, attachment_path: str | None) -> tuple[int, bool]:
    async with connection() as db:
        try:
            cur = await db.execute(
                "INSERT INTO inbox(telegram_message_id, telegram_chat_id, telegram_user_id, content_hash, raw_text, attachment_path) VALUES(?,?,?,?,?,?)",
                (message_id, chat_id, user_id, content_hash, raw_text, attachment_path),
            )
            await db.commit()
            return int(cur.lastrowid), True
        except aiosqlite.IntegrityError:
            row = await (await db.execute("SELECT id FROM inbox WHERE telegram_chat_id=? AND telegram_message_id=?", (chat_id, message_id))).fetchone()
            if row is None:
                raise
            return int(row["id"]), False


async def create_proposal(requester_user_id: int, inbox_id: int, source_text: str | None, payload: dict[str, Any]) -> int:
    async with connection() as db:
        cur = await db.execute(
            "INSERT INTO proposals(requester_user_id, inbox_id, source_text, payload_json) VALUES(?,?,?,?)",
            (requester_user_id, inbox_id, source_text, json.dumps(payload, ensure_ascii=False)),
        )
        await db.commit()
        return int(cur.lastrowid)


async def get_proposal(proposal_id: int) -> dict[str, Any] | None:
    async with connection() as db:
        row = await (await db.execute("SELECT * FROM proposals WHERE id=?", (proposal_id,))).fetchone()
    if not row:
        return None
    d = dict(row)
    d["payload"] = json.loads(d["payload_json"])
    return d


async def cancel_proposal_atomic(proposal_id: int, user_id: int) -> bool:
    async with connection() as db:
        try:
            await db.execute("BEGIN IMMEDIATE")
            # Authorize against the persisted requester, not a Telegram callback payload.
            # This runs under the same write transaction as the mutation.
            from .access_policy import proposal_action_allowed
            from .config import get_settings
            row = await (await db.execute(
                "SELECT requester_user_id FROM proposals WHERE id=? AND status='pending'",
                (proposal_id,),
            )).fetchone()
            if row is None:
                await db.rollback()
                return False
            requester_id = int(row['requester_user_id'])
            actor = await (await db.execute(
                "SELECT role FROM users WHERE telegram_user_id=? AND active=1",
                (user_id,),
            )).fetchone()
            role = str(actor['role']) if actor else None
            if not proposal_action_allowed(user_id, requester_id, role=role, settings=get_settings()):
                raise PermissionError('PROPOSAL_CANCEL_FORBIDDEN')
            cur = await db.execute(
                """
                UPDATE proposals
                SET status='cancelled', confirmed_by=?, confirmed_at=CURRENT_TIMESTAMP
                WHERE id=? AND status='pending'
                  AND (requester_user_id=? OR ?=1)
                """,
                (user_id, proposal_id, user_id, int(user_id != requester_id)),
            )
            if cur.rowcount != 1:
                await db.rollback()
                return False
            await db.commit()
            return True
        except Exception:
            await db.rollback()
            raise


async def insert_audit_tx(
    db: aiosqlite.Connection,
    actor_user_id: int,
    action: str,
    entity_type: str,
    entity_id: int | None,
    after: dict[str, Any] | None,
    proposal_id: int | None = None,
    before: dict[str, Any] | None = None,
) -> None:
    await db.execute(
        "INSERT INTO audit_log(actor_user_id, action, entity_type, entity_id, before_json, after_json, source_proposal_id) VALUES(?,?,?,?,?,?,?)",
        (
            actor_user_id,
            action,
            entity_type,
            entity_id,
            json.dumps(before, ensure_ascii=False, default=str) if before is not None else None,
            json.dumps(after, ensure_ascii=False, default=str) if after is not None else None,
            proposal_id,
        ),
    )


async def get_conversation_state(chat_id: int, user_id: int) -> dict[str, Any] | None:
    settings = get_settings()
    async with connection() as db:
        row = await (
            await db.execute(
                "SELECT * FROM conversation_state WHERE chat_id=? AND user_id=?",
                (chat_id, user_id),
            )
        ).fetchone()
    if not row:
        return None
    data = dict(row)
    try:
        updated = datetime.fromisoformat(str(data["updated_at"]).replace("Z", "+00:00"))
        if updated.tzinfo is None:
            updated = updated.replace(tzinfo=timezone.utc)
        if datetime.now(timezone.utc) - updated > timedelta(minutes=settings.conversation_ttl_minutes):
            await clear_conversation_state(chat_id, user_id)
            return None
    except Exception:
        return None
    raw_explicit = data.get("explicit_context_json")
    if raw_explicit:
        try:
            parsed = json.loads(raw_explicit)
            data["explicit_context"] = parsed if isinstance(parsed, dict) else {}
        except Exception:
            data["explicit_context"] = {}
    else:
        data["explicit_context"] = {}
    return data


async def set_conversation_state(
    chat_id: int,
    user_id: int,
    *,
    person: str | None = None,
    date_context: str | None = None,
    topic: str | None = None,
    category: str | None = None,
) -> None:
    async with connection() as db:
        await db.execute(
            """
            INSERT INTO conversation_state(chat_id,user_id,last_person,last_date_context,last_topic,last_category,updated_at)
            VALUES(?,?,?,?,?,?,CURRENT_TIMESTAMP)
            ON CONFLICT(chat_id,user_id) DO UPDATE SET
                last_person=COALESCE(excluded.last_person,conversation_state.last_person),
                last_date_context=COALESCE(excluded.last_date_context,conversation_state.last_date_context),
                last_topic=COALESCE(excluded.last_topic,conversation_state.last_topic),
                last_category=COALESCE(excluded.last_category,conversation_state.last_category),
                updated_at=CURRENT_TIMESTAMP
            """,
            (chat_id, user_id, person, date_context, topic, category),
        )
        await db.commit()



async def set_explicit_context(
    chat_id: int,
    user_id: int,
    *,
    person: str | None = None,
    date_context: str | None = None,
    topic: str | None = None,
    category: str | None = None,
    source_mode: str | None = None,
    replace: bool = False,
) -> dict[str, Any]:
    """Set user-controlled temporary context, separate from implicit query history.

    None means "leave unchanged" unless replace=True. This separation is important:
    mutation intents may inherit from explicit context, but never from an unrelated
    previous read-only query.
    """
    current: dict[str, Any] = {}
    if not replace:
        state = await get_conversation_state(chat_id, user_id)
        current = dict((state or {}).get("explicit_context") or {})
    updates = {
        "person": person,
        "date_context": date_context,
        "topic": topic,
        "category": category,
        "source_mode": source_mode,
    }
    for key, value in updates.items():
        if value is not None:
            current[key] = value
    # Remove empty values if caller explicitly passed an empty string.
    current = {k: v for k, v in current.items() if v not in {"", None}}
    raw = json.dumps(current, ensure_ascii=False) if current else None
    async with connection() as db:
        await db.execute(
            """
            INSERT INTO conversation_state(chat_id,user_id,explicit_context_json,updated_at)
            VALUES(?,?,?,CURRENT_TIMESTAMP)
            ON CONFLICT(chat_id,user_id) DO UPDATE SET
                explicit_context_json=excluded.explicit_context_json,
                updated_at=CURRENT_TIMESTAMP
            """,
            (chat_id, user_id, raw),
        )
        await db.commit()
    return current


async def clear_explicit_context(chat_id: int, user_id: int) -> None:
    async with connection() as db:
        await db.execute(
            "UPDATE conversation_state SET explicit_context_json=NULL, updated_at=CURRENT_TIMESTAMP WHERE chat_id=? AND user_id=?",
            (chat_id, user_id),
        )
        await db.commit()


async def clear_conversation_state(chat_id: int, user_id: int) -> None:
    async with connection() as db:
        await db.execute("DELETE FROM conversation_state WHERE chat_id=? AND user_id=?", (chat_id, user_id))
        await db.commit()


async def set_conversation_draft(chat_id: int, user_id: int, draft: dict[str, Any]) -> None:
    draft = dict(draft)
    # A nested JSON timestamp avoids changing SCHEMA_VERSION=3.
    draft['_draft_expires_at'] = (
        datetime.now(timezone.utc) + timedelta(minutes=get_settings().draft_ttl_minutes)
    ).isoformat()
    async with connection() as db:
        await db.execute(
            """
            INSERT INTO conversation_state(chat_id,user_id,draft_json,updated_at)
            VALUES(?,?,?,CURRENT_TIMESTAMP)
            ON CONFLICT(chat_id,user_id) DO UPDATE SET
                draft_json=excluded.draft_json, updated_at=CURRENT_TIMESTAMP
            """,
            (chat_id, user_id, json.dumps(draft, ensure_ascii=False)),
        )
        await db.commit()


async def get_conversation_draft(chat_id: int, user_id: int) -> dict[str, Any] | None:
    # Read before the generic conversation TTL deletes the row: the next user
    # input must receive an explicit 'expired' response instead of reaching AI.
    async with connection() as db:
        row = await (await db.execute(
            'SELECT draft_json,updated_at FROM conversation_state WHERE chat_id=? AND user_id=?',
            (chat_id,user_id))).fetchone()
    if not row or not row['draft_json']:
        return None
    try:
        draft = json.loads(row['draft_json'])
        if not isinstance(draft,dict):
            return None
        expiry = draft.get('_draft_expires_at')
        if expiry:
            expired = datetime.now(timezone.utc) >= datetime.fromisoformat(expiry)
        else:
            updated = datetime.fromisoformat(str(row['updated_at']).replace('Z','+00:00'))
            if updated.tzinfo is None:
                updated = updated.replace(tzinfo=timezone.utc)
            expired = datetime.now(timezone.utc) - updated > timedelta(minutes=get_settings().draft_ttl_minutes)
        if expired:
            return {'kind':'_expired_draft','expired_kind':draft.get('kind')}
        return draft
    except (ValueError,TypeError,KeyError):
        return None


async def replace_conversation_draft_if_current(chat_id: int, user_id: int,
                                                expected: dict[str, Any], replacement: dict[str, Any]) -> bool:
    """Atomic CAS on draft JSON: prevents old callback resurrecting cleared state."""
    replacement = dict(replacement)
    replacement['_draft_expires_at'] = (
        datetime.now(timezone.utc) + timedelta(minutes=get_settings().draft_ttl_minutes)
    ).isoformat()
    async with connection() as db:
        cursor = await db.execute(
            """UPDATE conversation_state SET draft_json=?, updated_at=CURRENT_TIMESTAMP
               WHERE chat_id=? AND user_id=? AND draft_json=?""",
            (json.dumps(replacement, ensure_ascii=False), chat_id, user_id,
             json.dumps(expected, ensure_ascii=False)),
        )
        await db.commit()
        return cursor.rowcount == 1


async def clear_conversation_draft_if_current(chat_id: int, user_id: int,
                                              draft: dict[str, Any]) -> bool:
    """Compare-and-swap clearing for destructive Telegram callbacks.

    The UPDATE succeeds only if the exact draft read for this button is still
    present. A new wizard, changed contents or renewed TTL cannot be erased by
    an old click, even when Telegram callbacks are processed concurrently.
    """
    raw = json.dumps(draft, ensure_ascii=False)
    async with connection() as db:
        cursor = await db.execute(
            """UPDATE conversation_state SET draft_json=NULL, updated_at=CURRENT_TIMESTAMP
               WHERE chat_id=? AND user_id=? AND draft_json=?""",
            (chat_id, user_id, raw),
        )
        await db.commit()
        return cursor.rowcount == 1


async def clear_conversation_draft(chat_id: int, user_id: int) -> None:
    async with connection() as db:
        await db.execute(
            "UPDATE conversation_state SET draft_json=NULL, updated_at=CURRENT_TIMESTAMP WHERE chat_id=? AND user_id=?",
            (chat_id, user_id),
        )
        await db.commit()


async def claim_digest_for_send(digest_date: str, recipient_user_id: int) -> bool:
    settings = get_settings()
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=settings.digest_retry_stale_minutes)).strftime("%Y-%m-%d %H:%M:%S")
    async with connection() as db:
        try:
            await db.execute("BEGIN IMMEDIATE")
            row = await (
                await db.execute(
                    "SELECT status, attempted_at, attempt_count FROM digest_log WHERE digest_date=? AND recipient_user_id=?",
                    (digest_date, recipient_user_id),
                )
            ).fetchone()
            if row:
                if row["status"] == "sent" or row["attempt_count"] >= settings.notification_max_attempts:
                    await db.rollback()
                    return False
                if row["status"] in {"sending", "failed"} and row["attempted_at"] and row["attempted_at"] >= cutoff:
                    await db.rollback()
                    return False
                await db.execute(
                    "UPDATE digest_log SET status='sending', attempted_at=CURRENT_TIMESTAMP, attempt_count=attempt_count+1, last_error=NULL WHERE digest_date=? AND recipient_user_id=?",
                    (digest_date, recipient_user_id),
                )
            else:
                await db.execute(
                    "INSERT INTO digest_log(digest_date,recipient_user_id,status,attempted_at,attempt_count) VALUES(?,?,'sending',CURRENT_TIMESTAMP,1)",
                    (digest_date, recipient_user_id),
                )
            await db.commit()
            return True
        except Exception:
            await db.rollback()
            raise


async def mark_digest_sent(digest_date: str, recipient_user_id: int) -> None:
    async with connection() as db:
        await db.execute(
            "UPDATE digest_log SET status='sent', sent_at=CURRENT_TIMESTAMP, last_error=NULL WHERE digest_date=? AND recipient_user_id=?",
            (digest_date, recipient_user_id),
        )
        await db.commit()


async def mark_digest_failed(digest_date: str, recipient_user_id: int, error: str) -> None:
    async with connection() as db:
        await db.execute(
            "UPDATE digest_log SET status='failed', last_error=? WHERE digest_date=? AND recipient_user_id=?",
            ("delivery_failed", digest_date, recipient_user_id),
        )
        await db.commit()


async def digest_recipients() -> list[int]:
    async with connection() as db:
        rows = await (
            await db.execute("SELECT telegram_user_id FROM users WHERE active=1 AND digest_enabled=1")
        ).fetchall()
    # Final authorization gate is applied by caller against settings.allowed_ids.
    return [int(row["telegram_user_id"]) for row in rows]

async def infer_person_for_activity(label: str | None) -> str | None:
    """Infer only if a casefolded activity uniquely belongs to one active person."""
    if not label or not label.strip():
        return None
    needle = label.strip().casefold()
    async with connection() as db:
        rows = await (await db.execute(
            """
            SELECT p.id,p.name,t.category,t.title FROM schedule_templates t
            JOIN people p ON p.id=t.person_id
            WHERE t.active=1 AND p.active=1
              AND (t.valid_until IS NULL OR t.valid_until>=date('now'))
            UNION ALL
            SELECT p.id,p.name,e.category,e.title FROM events e
            JOIN people p ON p.id=e.person_id
            WHERE e.status='active' AND e.deleted_at IS NULL AND p.active=1
              AND COALESCE(e.end_date,e.event_date)>=date('now')
            """
        )).fetchall()
    matches = {int(r["id"]): str(r["name"]) for r in rows
               if needle in str(r["category"] or "").casefold()
               or needle in str(r["title"] or "").casefold()}
    return next(iter(matches.values())) if len(matches) == 1 else None


async def record_ai_usage(
    *,
    provider: str,
    model: str,
    purpose: str,
    input_tokens: int,
    output_tokens: int,
    cache_hit_tokens: int = 0,
    cache_miss_tokens: int = 0,
    image_count: int = 0,
    latency_ms: int | None = None,
) -> None:
    """Store counters only; prompt/response contents are deliberately excluded."""
    async with connection() as db:
        await db.execute(
            """
            INSERT INTO ai_usage(
                provider, model, purpose,
                input_tokens, output_tokens,
                cache_hit_tokens, cache_miss_tokens,
                image_count, latency_ms
            ) VALUES(?,?,?,?,?,?,?,?,?)
            """,
            (
                str(provider)[:40],
                str(model)[:120],
                str(purpose)[:80],
                max(0, int(input_tokens or 0)),
                max(0, int(output_tokens or 0)),
                max(0, int(cache_hit_tokens or 0)),
                max(0, int(cache_miss_tokens or 0)),
                max(0, int(image_count or 0)),
                int(latency_ms) if latency_ms is not None else None,
            ),
        )
        await db.commit()


async def get_ai_usage_summary(days: int = 30) -> dict[str, Any]:
    days = max(1, min(int(days), 3650))
    modifier = f"-{days} days"

    async with connection() as db:
        row = await (
            await db.execute(
                """
                SELECT
                    COUNT(*) AS calls,
                    COALESCE(SUM(input_tokens),0) AS input_tokens,
                    COALESCE(SUM(output_tokens),0) AS output_tokens,
                    COALESCE(SUM(cache_hit_tokens),0) AS cache_hit_tokens,
                    COALESCE(SUM(cache_miss_tokens),0) AS cache_miss_tokens,
                    COALESCE(SUM(image_count),0) AS image_count,
                    COALESCE(SUM(CASE WHEN image_count > 0 THEN 1 ELSE 0 END),0) AS vision_calls
                FROM ai_usage
                WHERE created_at >= datetime('now', ?)
                """,
                (modifier,),
            )
        ).fetchone()

        purpose_rows = await (
            await db.execute(
                """
                SELECT
                    purpose,
                    COUNT(*) AS calls,
                    COALESCE(SUM(input_tokens),0) AS input_tokens,
                    COALESCE(SUM(output_tokens),0) AS output_tokens
                FROM ai_usage
                WHERE created_at >= datetime('now', ?)
                GROUP BY purpose
                ORDER BY (SUM(input_tokens)+SUM(output_tokens)) DESC, purpose
                """,
                (modifier,),
            )
        ).fetchall()

        provider_rows = await (
            await db.execute(
                """
                SELECT provider,model,COUNT(*) calls,
                       COALESCE(SUM(input_tokens),0) input_tokens,
                       COALESCE(SUM(output_tokens),0) output_tokens,
                       COALESCE(SUM(image_count),0) image_count
                FROM ai_usage
                WHERE created_at >= datetime('now', ?)
                GROUP BY provider,model
                ORDER BY calls DESC, provider, model
                """,
                (modifier,),
            )
        ).fetchall()

    result = dict(row) if row else {
        "calls": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_hit_tokens": 0,
        "cache_miss_tokens": 0,
        "image_count": 0,
        "vision_calls": 0,
    }
    result["purposes"] = [dict(r) for r in purpose_rows]
    result["providers"] = [dict(r) for r in provider_rows]
    return result



async def create_wizard_session(
    *,
    kind: str,
    chat_id: int,
    user_id: int,
    inbox_id: int | None = None,
    file_path: str | None = None,
    file_sha256: str | None = None,
    instruction: str | None = None,
    status: str = "choose_person",
    ttl_minutes: int = 60,
) -> int:
    async with connection() as db:
        cur = await db.execute(
            """
            INSERT INTO wizard_sessions(
                kind,chat_id,user_id,status,inbox_id,file_path,file_sha256,instruction,expires_at
            ) VALUES(?,?,?,?,?,?,?,?,datetime('now', ?))
            """,
            (kind, chat_id, user_id, status, inbox_id, file_path, file_sha256, instruction, f"+{max(5,int(ttl_minutes))} minutes"),
        )
        await db.commit()
        return int(cur.lastrowid)


async def get_wizard_session(session_id: int, *, chat_id: int, user_id: int) -> dict[str, Any] | None:
    async with connection() as db:
        row = await (
            await db.execute(
                """
                SELECT * FROM wizard_sessions
                WHERE id=? AND chat_id=? AND user_id=? AND expires_at>CURRENT_TIMESTAMP
                """,
                (session_id, chat_id, user_id),
            )
        ).fetchone()
    if not row:
        return None
    d = dict(row)
    if d.get("payload_json"):
        try:
            d["payload"] = json.loads(d["payload_json"])
        except Exception:
            d["payload"] = None
    return d


async def update_wizard_session(session_id: int, *, chat_id: int, user_id: int, **fields: Any) -> bool:
    allowed = {
        "status", "person_id", "category_key", "payload_json", "proposal_id",
        "file_path", "instruction",
    }
    updates = {k: v for k, v in fields.items() if k in allowed}
    if not updates:
        return False
    cols = ", ".join(f"{k}=?" for k in updates)
    values = list(updates.values()) + [session_id, chat_id, user_id]
    async with connection() as db:
        cur = await db.execute(
            f"UPDATE wizard_sessions SET {cols} WHERE id=? AND chat_id=? AND user_id=? AND expires_at>CURRENT_TIMESTAMP",
            tuple(values),
        )
        await db.commit()
        return cur.rowcount == 1


async def wizard_by_proposal(proposal_id: int, *, user_id: int) -> dict[str, Any] | None:
    async with connection() as db:
        row = await (
            await db.execute(
                "SELECT * FROM wizard_sessions WHERE proposal_id=? AND user_id=? ORDER BY id DESC LIMIT 1",
                (proposal_id, user_id),
            )
        ).fetchone()
    return dict(row) if row else None


async def close_wizard_by_proposal(proposal_id: int, *, user_id: int, status: str) -> None:
    async with connection() as db:
        await db.execute(
            "UPDATE wizard_sessions SET status=? WHERE proposal_id=? AND user_id=?",
            (status, proposal_id, user_id),
        )
        await db.commit()


async def wizard_referenced_paths() -> set[str]:
    async with connection() as db:
        rows = await (
            await db.execute(
                """
                SELECT file_path FROM wizard_sessions
                WHERE file_path IS NOT NULL AND status NOT IN ('committed','cancelled','expired')
                  AND expires_at>CURRENT_TIMESTAMP
                """
            )
        ).fetchall()
    return {str(r["file_path"]) for r in rows if r["file_path"]}


async def expire_wizards() -> list[str]:
    """Mark expired sessions and return their attachment paths for optional cleanup."""
    async with connection() as db:
        rows = await (
            await db.execute(
                """
                SELECT id,file_path FROM wizard_sessions
                WHERE expires_at<=CURRENT_TIMESTAMP
                  AND status NOT IN ('committed','cancelled','expired')
                """
            )
        ).fetchall()
        if rows:
            ids = [int(r["id"]) for r in rows]
            marks = ",".join("?" for _ in ids)
            await db.execute(f"UPDATE wizard_sessions SET status='expired' WHERE id IN ({marks})", tuple(ids))
            await db.commit()
    return [str(r["file_path"]) for r in rows if r["file_path"]]



async def create_manual_edit_session(
    *,
    chat_id: int,
    user_id: int,
    person_id: int,
    target_type: str,
    target_id: int,
    target_date: str,
    ttl_minutes: int = 60,
) -> int:
    if target_type not in {"event", "template"}:
        raise ValueError("Unsupported manual edit target")
    async with connection() as db:
        cur = await db.execute(
            """
            INSERT INTO manual_edit_sessions(
                chat_id,user_id,person_id,target_type,target_id,target_date,status,expires_at
            ) VALUES(?,?,?,?,?,?,'open',datetime('now', ?))
            """,
            (
                chat_id, user_id, person_id, target_type, target_id, target_date,
                f"+{max(5, int(ttl_minutes))} minutes",
            ),
        )
        await db.commit()
        return int(cur.lastrowid)


async def get_manual_edit_session(session_id: int, *, chat_id: int, user_id: int) -> dict[str, Any] | None:
    async with connection() as db:
        row = await (
            await db.execute(
                """
                SELECT s.*, p.name person_name
                FROM manual_edit_sessions s
                JOIN people p ON p.id=s.person_id
                WHERE s.id=? AND s.chat_id=? AND s.user_id=?
                  AND s.expires_at>CURRENT_TIMESTAMP
                """,
                (session_id, chat_id, user_id),
            )
        ).fetchone()
    if not row:
        return None
    out = dict(row)
    if out.get("pending_json"):
        try:
            out["pending"] = json.loads(out["pending_json"])
        except Exception:
            out["pending"] = {}
    else:
        out["pending"] = {}
    return out


async def set_manual_time_picker_state(
    session_id: int,
    *,
    chat_id: int,
    user_id: int,
    start_time: str | None,
    end_time: str | None,
    reset: bool = False,
) -> bool:
    """Persist picker values under the owning user; no calendar mutation."""
    from .manual_time_picker import normalize_time_choice

    start = normalize_time_choice(start_time)
    end = normalize_time_choice(end_time)
    async with connection() as db:
        cur = await db.execute(
            """
            UPDATE manual_edit_sessions
               SET status='time_picker',pending_field='time',pending_json=?
             WHERE id=? AND chat_id=? AND user_id=? AND expires_at>CURRENT_TIMESTAMP
               AND (status IN ('open','await_input','await_confirm')
                    OR (status='time_picker' AND NOT ?))
            """,
            (json.dumps({"start_time": start, "end_time": end}, ensure_ascii=False),
             session_id, chat_id, user_id, int(reset)),
        )
        await db.commit()
        return cur.rowcount == 1


async def set_manual_edit_pending(
    session_id: int,
    *,
    chat_id: int,
    user_id: int,
    field_name: str,
    changes: dict[str, Any],
) -> bool:
    async with connection() as db:
        cur = await db.execute(
            """
            UPDATE manual_edit_sessions
            SET pending_field=?, pending_json=?, status='await_confirm'
            WHERE id=? AND chat_id=? AND user_id=?
              AND status IN ('open','await_input','await_confirm','time_picker')
              AND expires_at>CURRENT_TIMESTAMP
            """,
            (field_name, json.dumps(changes, ensure_ascii=False), session_id, chat_id, user_id),
        )
        await db.commit()
        return cur.rowcount == 1


async def set_manual_edit_status(
    session_id: int,
    *,
    chat_id: int,
    user_id: int,
    status: str,
    pending_field: str | None = None,
) -> bool:
    async with connection() as db:
        cur = await db.execute(
            """
            UPDATE manual_edit_sessions
            SET status=?, pending_field=?
            WHERE id=? AND chat_id=? AND user_id=? AND expires_at>CURRENT_TIMESTAMP
            """,
            (status, pending_field, session_id, chat_id, user_id),
        )
        await db.commit()
        return cur.rowcount == 1


async def manual_target_snapshot(
    *,
    target_type: str,
    target_id: int,
    target_date: str,
    person_id_value: int,
) -> dict[str, Any] | None:
    async with connection() as db:
        if target_type == "event":
            row = await (
                await db.execute(
                    """
                    SELECT e.*, p.name person_name
                    FROM events e JOIN people p ON p.id=e.person_id
                    WHERE e.id=? AND e.person_id=? AND e.status='active' AND e.deleted_at IS NULL
                    """,
                    (target_id, person_id_value),
                )
            ).fetchone()
            return dict(row) if row else None

        row = await (
            await db.execute(
                """
                SELECT t.*, p.name person_name,
                       o.action override_action, o.new_date, o.new_start_time, o.new_end_time,
                       o.title_override, o.location_override, o.category_override
                FROM schedule_templates t
                JOIN people p ON p.id=t.person_id
                LEFT JOIN overrides o ON o.template_id=t.id AND o.original_date=?
                WHERE t.id=? AND t.person_id=? AND t.active=1
                """,
                (target_date, target_id, person_id_value),
            )
        ).fetchone()
        if not row:
            return None
        d = dict(row)
        if d.get("override_action") == "cancel":
            return None
        original = date.fromisoformat(target_date)
        if (original.weekday() != int(d['weekday'])
            or (d.get('valid_from') and target_date < d['valid_from'])
            or (d.get('valid_until') and target_date > d['valid_until'])
            or (d.get('week_parity') in {'even', 'odd'} and
                d['week_parity'] != ('even' if original.isocalendar().week % 2 == 0 else 'odd'))):
            return None
        d['original_date'] = target_date
        d['display_date'] = d.get('new_date') if d.get('override_action') == 'move' else target_date
        d["title"] = d.get("title_override") or d.get("title")
        d["start_time"] = (d["new_start_time"] or None) if d.get("new_start_time") is not None else d.get("start_time")
        d["end_time"] = (d["new_end_time"] or None) if d.get("new_end_time") is not None else d.get("end_time")
        d["location"] = d.get("location_override")
        d["category"] = d.get("category_override") or d.get("category")
        return d


async def apply_manual_edit_atomic(
    session_id: int,
    *,
    chat_id: int,
    user_id: int,
    action: str = "update",
) -> dict[str, Any]:
    """Apply a deterministic manual schedule correction without calling any model."""
    # v0.8.11 containment: legacy manual commits have only a single approval.
    # Do not permit bypassing the new durable two-consent AI edit session.
    if get_settings().ai_edit_v0811_enabled:
        raise PermissionError("AI_EDIT_V0811_LEGACY_MANUAL_WRITE_BLOCKED")
    async with connection() as db:
        try:
            await db.execute("BEGIN IMMEDIATE")
            srow = await (
                await db.execute(
                    """
                    SELECT s.*, p.name person_name
                    FROM manual_edit_sessions s
                    JOIN people p ON p.id=s.person_id
                    WHERE s.id=? AND s.chat_id=? AND s.user_id=?
                      AND s.expires_at>CURRENT_TIMESTAMP
                    """,
                    (session_id, chat_id, user_id),
                )
            ).fetchone()
            if not srow:
                raise ValueError("Сессия ручной правки истекла")
            s = dict(srow)
            if s["status"] not in {"open", "await_confirm"}:
                raise ValueError("Эта правка уже завершена")

            pending = {}
            if s.get("pending_json"):
                try:
                    pending = json.loads(s["pending_json"])
                except Exception as exc:
                    raise ValueError("Повреждены данные ручной правки") from exc

            target_type = str(s["target_type"])
            target_id = int(s["target_id"])
            target_date = str(s["target_date"])
            pid = int(s["person_id"])

            if target_type == "event":
                row = await (
                    await db.execute(
                        """
                        SELECT e.*, p.name person_name
                        FROM events e JOIN people p ON p.id=e.person_id
                        WHERE e.id=? AND e.person_id=? AND e.status='active' AND e.deleted_at IS NULL
                        """,
                        (target_id, pid),
                    )
                ).fetchone()
                if not row:
                    raise ValueError("Запись уже изменена или удалена")
                before = dict(row)
                # New transactional safety gate: the legacy manual editor must
                # not bypass restrictions of the unsupported duty time model.
                from .categories import category_key_for_value
                if category_key_for_value(before.get('category_key') or before.get('category')) == 'duty':
                    raise ValueError('DUTY_SAFETY_BLOCK: use a separately validated duty workflow')

                if action == "delete_occurrence":
                    linked_period = (
                        before.get("category_key") == "school_holiday"
                        and before.get("source")
                        and str(before.get("source")).startswith("proposal:")
                    )
                    if linked_period:
                        group_rows = await (
                            await db.execute(
                                """
                                SELECT * FROM events
                                WHERE source=? AND category_key='school_holiday'
                                  AND status='active' AND deleted_at IS NULL
                                """,
                                (before["source"],),
                            )
                        ).fetchall()
                        await db.execute(
                            """
                            UPDATE events SET status='cancelled',deleted_at=CURRENT_TIMESTAMP,updated_at=CURRENT_TIMESTAMP
                            WHERE source=? AND category_key='school_holiday'
                              AND status='active' AND deleted_at IS NULL
                            """,
                            (before["source"],),
                        )
                        for gr in group_rows:
                            g = dict(gr)
                            await insert_audit_tx(
                                db, user_id, "manual_delete_period", "event", int(g["id"]),
                                {"status": "cancelled", "event_date": g["event_date"], "end_date": g["end_date"],
                                 "title": g["title"]},
                                before=g,
                            )
                        after = {"status": "cancelled", "date": target_date, "title": before["title"], "person": s["person_name"]}
                    else:
                        await db.execute(
                            """
                            UPDATE events SET status='cancelled',deleted_at=CURRENT_TIMESTAMP,updated_at=CURRENT_TIMESTAMP
                            WHERE id=? AND person_id=? AND status='active' AND deleted_at IS NULL
                            """,
                            (target_id, pid),
                        )
                        after = {"status": "cancelled", "date": target_date, "title": before["title"], "person": s["person_name"]}
                        await insert_audit_tx(db, user_id, "manual_delete", "event", target_id, after, before=before)
                    final_status = "applied"
                elif action == "update":
                    if not pending:
                        raise ValueError("Нет подготовленного изменения")
                    title = pending["title"] if "title" in pending else before["title"]
                    start_time = pending["start_time"] if "start_time" in pending else before["start_time"]
                    end_time = pending["end_time"] if "end_time" in pending else before["end_time"]
                    location = pending["location"] if "location" in pending else before["location"]
                    category = pending["category"] if "category" in pending else before["category"]
                    category_key = pending["category_key"] if "category_key" in pending else before.get("category_key")
                    event_date = pending["event_date"] if "event_date" in pending else before["event_date"]
                    end_date = pending["end_date"] if "end_date" in pending else before["end_date"]

                    # School-holiday rows created together share source=proposal:N.
                    # Range edits therefore remain atomic for linked children without
                    # adding a second grouping table.
                    linked_period = (
                        before.get("category_key") == "school_holiday"
                        and before.get("source")
                        and str(before.get("source")).startswith("proposal:")
                    )
                    if linked_period and ("event_date" in pending or "end_date" in pending):
                        group_rows = await (
                            await db.execute(
                                """
                                SELECT * FROM events
                                WHERE source=? AND category_key='school_holiday'
                                  AND status='active' AND deleted_at IS NULL
                                """,
                                (before["source"],),
                            )
                        ).fetchall()
                        await db.execute(
                            """
                            UPDATE events SET event_date=?,end_date=?,updated_at=CURRENT_TIMESTAMP
                            WHERE source=? AND category_key='school_holiday'
                              AND status='active' AND deleted_at IS NULL
                            """,
                            (event_date, end_date, before["source"]),
                        )
                        for gr in group_rows:
                            g = dict(gr)
                            g_after = {**g, "event_date": event_date, "end_date": end_date}
                            await insert_audit_tx(
                                db, user_id, "manual_edit_period", "event", int(g["id"]),
                                g_after, before=g
                            )
                    else:
                        await db.execute(
                            """
                            UPDATE events SET
                              title=?,start_time=?,end_time=?,location=?,category=?,category_key=?,
                              event_date=?,end_date=?,updated_at=CURRENT_TIMESTAMP
                            WHERE id=? AND person_id=? AND status='active' AND deleted_at IS NULL
                            """,
                            (
                                title, start_time, end_time, location, category, category_key,
                                event_date, end_date, target_id, pid,
                            ),
                        )
                    after = {
                        "title": title, "date": event_date, "event_date": event_date, "end_date": end_date,
                        "start_time": start_time, "end_time": end_time,
                        "location": location, "category": category, "person": s["person_name"],
                    }
                    if not (
                        before.get("category_key") == "school_holiday"
                        and before.get("source")
                        and str(before.get("source")).startswith("proposal:")
                        and ("event_date" in pending or "end_date" in pending)
                    ):
                        await insert_audit_tx(db, user_id, "manual_edit", "event", target_id, after, before=before)
                    final_status = "applied"
                else:
                    raise ValueError("Недопустимое действие для разового события")

            else:
                row = await (
                    await db.execute(
                        """
                        SELECT t.*, p.name person_name,
                               o.action override_action, o.new_date, o.new_start_time, o.new_end_time,
                               o.title_override, o.location_override, o.category_override
                        FROM schedule_templates t
                        JOIN people p ON p.id=t.person_id
                        LEFT JOIN overrides o ON o.template_id=t.id AND o.original_date=?
                        WHERE t.id=? AND t.person_id=? AND t.active=1
                        """,
                        (target_date, target_id, pid),
                    )
                ).fetchone()
                if not row:
                    raise ValueError("Шаблон уже изменён или удалён")
                before = dict(row)
                from .categories import category_key_for_value
                if category_key_for_value(before.get('category_key') or before.get('category')) == 'duty':
                    raise ValueError('DUTY_SAFETY_BLOCK: recurring duty changes are unsupported')
                if before.get('override_action') == 'cancel':
                    raise ValueError('Это появление уже отменено')
                original = date.fromisoformat(target_date)
                if (original.weekday() != int(before['weekday'])
                    or (before.get('valid_from') and target_date < before['valid_from'])
                    or (before.get('valid_until') and target_date > before['valid_until'])
                    or (before.get('week_parity') in {'even', 'odd'} and
                        before['week_parity'] != ('even' if original.isocalendar().week % 2 == 0 else 'odd'))):
                    raise ValueError('Занятие уже изменилось; выберите день заново')

                if action == "delete_occurrence":
                    await db.execute(
                        """
                        INSERT INTO overrides(template_id,original_date,action,source)
                        VALUES(?,?,'cancel','manual_editor')
                        ON CONFLICT(template_id,original_date) DO UPDATE SET
                          action='cancel',new_date=NULL,new_start_time=NULL,new_end_time=NULL,
                          title_override=NULL,location_override=NULL,category_override=NULL,source='manual_editor'
                        """,
                        (target_id, target_date),
                    )
                    after = {"status": "cancelled_occurrence", "date": target_date, "title": before["title"], "person": s["person_name"]}
                    await insert_audit_tx(db, user_id, "manual_delete_occurrence", "template", target_id, after, before=before)
                    final_status = "applied"
                elif action == "delete_series":
                    cutoff = (datetime.fromisoformat(target_date) - timedelta(days=1)).date().isoformat()
                    valid_from = before.get("valid_from")
                    if valid_from is None or str(valid_from) <= cutoff:
                        await db.execute(
                            """
                            UPDATE schedule_templates
                            SET valid_until=CASE
                                WHEN valid_until IS NULL OR valid_until>? THEN ?
                                ELSE valid_until END,
                                updated_at=CURRENT_TIMESTAMP
                            WHERE id=? AND person_id=? AND active=1
                            """,
                            (cutoff, cutoff, target_id, pid),
                        )
                    else:
                        await db.execute(
                            "UPDATE schedule_templates SET active=0,updated_at=CURRENT_TIMESTAMP WHERE id=? AND person_id=? AND active=1",
                            (target_id, pid),
                        )
                    after = {"status": "series_closed", "title": before["title"], "person": s["person_name"], "valid_until": cutoff}
                    await insert_audit_tx(db, user_id, "manual_delete_series", "template", target_id, after, before=before)
                    final_status = "applied"
                elif action == "update":
                    if not pending:
                        raise ValueError("Нет подготовленного изменения")
                    existing_title = before.get("title_override")
                    existing_start = before.get("new_start_time")
                    existing_end = before.get("new_end_time")
                    existing_location = before.get("location_override")
                    existing_category = before.get("category_override")
                    title_override = pending["title"] if "title" in pending else existing_title
                    # In overrides, NULL means inherit the template value.
                    # Empty text means explicitly remove the time for this day.
                    start_override = (pending["start_time"] or "") if "start_time" in pending else existing_start
                    end_override = (pending["end_time"] or "") if "end_time" in pending else existing_end
                    location_override = pending["location"] if "location" in pending else existing_location
                    category_override = pending["category"] if "category" in pending else existing_category
                    await db.execute(
                        """
                        INSERT INTO overrides(
                          template_id,original_date,action,new_date,new_start_time,new_end_time,
                          title_override,location_override,category_override,source
                        ) VALUES(?,?,?,?,?,?,?, ?,?,'manual_editor')
                        ON CONFLICT(template_id,original_date) DO UPDATE SET
                          action=excluded.action,
                          new_date=excluded.new_date,
                          new_start_time=excluded.new_start_time,
                          new_end_time=excluded.new_end_time,
                          title_override=excluded.title_override,
                          location_override=excluded.location_override,
                          category_override=excluded.category_override,
                          source='manual_editor'
                        """,
                        (
                            target_id, target_date,
                            'move' if before.get('override_action') == 'move' else 'modify',
                            before.get('new_date') if before.get('override_action') == 'move' else None,
                            start_override, end_override,
                            title_override, location_override, category_override,
                        ),
                    )
                    after = {
                        "title": title_override or before["title"],
                        "date": before.get('new_date') if before.get('override_action') == 'move' else target_date,
                        "start_time": (start_override or None) if start_override is not None else before["start_time"],
                        "end_time": (end_override or None) if end_override is not None else before["end_time"],
                        "location": location_override,
                        "category": category_override or before["category"],
                        "person": s["person_name"],
                    }
                    await insert_audit_tx(db, user_id, "manual_edit_occurrence", "template", target_id, after, before=before)
                    final_status = "applied"
                else:
                    raise ValueError("Неизвестное действие")

            cur = await db.execute(
                """
                UPDATE manual_edit_sessions SET status=?,pending_field=NULL
                WHERE id=? AND chat_id=? AND user_id=? AND status IN ('open','await_confirm')
                """,
                (final_status, session_id, chat_id, user_id),
            )
            if cur.rowcount != 1:
                raise ValueError("Правка уже была применена")
            await db.commit()
            return after
        except Exception:
            await db.rollback()
            raise



async def backfill_category_keys() -> None:
    """Unicode-safe category-key backfill, including legacy custom categories."""
    from .categories import _category_fold, category_key_for_value

    async with connection() as db:
        aliases = await (await db.execute(
            """SELECT a.alias, a.category_key, c.display_name
               FROM category_aliases a JOIN categories c ON c.category_key=a.category_key"""
        )).fetchall()
        display_rows = await (await db.execute(
            "SELECT category_key,display_name FROM categories"
        )).fetchall()
        lookup = {_category_fold(str(r['display_name'])): str(r['category_key'])
                  for r in display_rows}
        lookup.update({_category_fold(str(r['alias'])): str(r['category_key'])
                       for r in aliases})
        for table in ('events', 'schedule_templates'):
            rows = await (await db.execute(
                f"SELECT id,category FROM {table} WHERE category_key IS NULL OR category_key=''"
            )).fetchall()
            for row in rows:
                value = str(row['category'] or '')
                key = lookup.get(_category_fold(value)) or category_key_for_value(value)
                await db.execute(f"UPDATE {table} SET category_key=? WHERE id=?",
                                 (key, row['id']))
        await db.commit()
