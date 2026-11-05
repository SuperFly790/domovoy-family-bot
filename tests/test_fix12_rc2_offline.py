"""FIX12 RC2 isolated regression tests; real SQLite engine, no Telegram or HTTP.

Source-extracted functions deliberately avoid importing aiogram/aiosqlite in this
non-Windows environment. The full installed-app harness remains a release gate.
"""
from __future__ import annotations

import ast
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone, timedelta, date
from pathlib import Path
import secrets
import json
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from zoneinfo import ZoneInfo
from app.duty_safety import is_duty_text, proposal_issue

ROOT = Path(__file__).resolve().parents[1]


def source_function(filename, name, scope):
    if filename == 'app/domain.py' and name == 'build_proposal':
        scope.setdefault('is_duty_text', is_duty_text)
        scope.setdefault('proposal_issue', proposal_issue)
    tree = ast.parse((ROOT / filename).read_text(encoding='utf-8'))
    func = next(f for f in tree.body if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)) and f.name == name)
    func.decorator_list = []
    scope.setdefault('__name__', '__rc2_offline__')
    mod = ast.Module(body=[ast.ImportFrom(module='__future__', names=[ast.alias(name='annotations')], level=0), func], type_ignores=[])
    exec(compile(ast.fix_missing_locations(mod), f'<{filename}:{name}>', 'exec'), scope)
    return scope[name]


class Cursor:
    def __init__(self, cursor):
        self.cursor = cursor
        self.rowcount = cursor.rowcount
    async def fetchone(self):
        return self.cursor.fetchone()
    async def fetchall(self):
        return self.cursor.fetchall()


class AsyncConn:
    def __init__(self, conn):
        self.conn = conn
    async def execute(self, sql, params=()):
        return Cursor(self.conn.execute(sql, params))
    async def commit(self):
        self.conn.commit()
    async def rollback(self):
        self.conn.rollback()


class DbFixture:
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dbfile = Path(self.tmp.name) / 'isolated.db'
        self.conn = sqlite3.connect(self.dbfile)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript('''
            CREATE TABLE people(id INTEGER PRIMARY KEY, active INTEGER NOT NULL DEFAULT 1);
            CREATE TABLE proposals(id INTEGER PRIMARY KEY, requester_user_id INTEGER,
                                   confirmed_by INTEGER, status TEXT, payload_json TEXT);
            CREATE TABLE runtime_settings(key TEXT PRIMARY KEY, value TEXT, updated_by INTEGER);
            CREATE TABLE audit_log(id INTEGER PRIMARY KEY, actor_user_id INTEGER, action TEXT,
                                   entity_type TEXT, entity_id INTEGER, before_json TEXT,
                                   after_json TEXT, source_proposal_id INTEGER);
            CREATE TABLE conversation_state(chat_id INTEGER, user_id INTEGER, draft_json TEXT,
                        updated_at TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(chat_id,user_id));
            CREATE TABLE events(id INTEGER PRIMARY KEY,person_id INTEGER,event_date TEXT,
                                end_date TEXT,category_key TEXT,status TEXT,deleted_at TEXT);
        ''')
        self.conn.execute('INSERT INTO people(id,active) VALUES(4,1),(5,0)')
        self.conn.commit()
    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()
    @asynccontextmanager
    async def connection(self):
        yield AsyncConn(self.conn)


class TestDraftExpiry(DbFixture, unittest.IsolatedAsyncioTestCase):
    async def test_d01_save_refreshes_ttl_after_activity(self):
        now = [datetime(2026, 10, 17, 9, 0, tzinfo=timezone.utc)]
        class Clock:
            @staticmethod
            def now(tz): return now[0]
        scope = {'connection': self.connection, 'datetime': Clock, 'timedelta': timedelta,
                 'timezone': timezone, 'json': json,
                 'get_settings': lambda: SimpleNamespace(draft_ttl_minutes=30)}
        set_draft = source_function('app/db.py', 'set_conversation_draft', scope)
        draft = {'kind': 'group_schedule', 'source_text': 'source'}
        await set_draft(1, 10, draft)
        before = json.loads(self.conn.execute('SELECT draft_json FROM conversation_state').fetchone()[0])
        now[0] += timedelta(minutes=18)
        await set_draft(1, 10, before)
        after = json.loads(self.conn.execute('SELECT draft_json FROM conversation_state').fetchone()[0])
        self.assertEqual(datetime.fromisoformat(after['_draft_expires_at'])-now[0], timedelta(minutes=30))
        self.assertGreater(after['_draft_expires_at'], before['_draft_expires_at'])

    async def test_d02_expired_draft_allows_next_text_and_switch(self):
        actions = []
        class Message:
            from_user = SimpleNamespace(id=10)
            chat = SimpleNamespace(id=1)
            async def answer(self, text, **kwargs): actions.append(text)
        async def expired(*args): return {'kind':'_expired_draft','expired_kind':'group_schedule'}
        async def clear(*args): actions.append('CLEARED')
        scope = {'get_conversation_draft': expired, 'clear_conversation_draft': clear}
        protect = source_function('app/main.py', 'protect_draft_for_switch', scope)
        result = await protect(Message(), 'manual_edit')
        self.assertFalse(result)
        self.assertEqual(actions, ['CLEARED'])
        scope = {'get_conversation_draft': expired, 'clear_conversation_draft': clear}
        consume = source_function('app/main.py', '_try_continue_draft', scope)
        result = await consume(Message(), 'Новый запрос', 123)
        self.assertFalse(result)
        self.assertTrue(any('Обрабатываю новое сообщение' in s for s in actions))


class TestBmxConsent(DbFixture, unittest.IsolatedAsyncioTestCase):
    def init_scope(self):
        scope = {'connection': self.connection, 'json': json}
        audit = source_function('app/db.py', 'insert_audit_tx', scope)
        validate = source_function('app/db.py', '_validate_bmx_group_consent_tx', scope)
        save = source_function('app/db.py', 'set_person_bmx_group', scope)
        skip = source_function('app/db.py', 'skip_person_bmx_group', scope)
        return save, skip
    def proposal(self, id_, group, person='4', confirmed_by=10):
        payload=json.dumps({'bmx_group_selection':{'person_id':person,'group':group}})
        self.conn.execute('INSERT INTO proposals VALUES(?,?,?,?,?)',
                          (id_,confirmed_by,confirmed_by,'applied',payload))
        self.conn.commit()

    async def test_d04_stale_proposal_cannot_set_group_after_newer_import(self):
        self.proposal(10,'младшая'); self.proposal(11,'средняя')
        save,_ = self.init_scope()
        with self.assertRaisesRegex(ValueError, 'BMX_GROUP_STALE_CONSENT'):
            await save(4,'младшая',actor_user_id=10,proposal_id=10)
        self.assertIsNone(self.conn.execute("SELECT value FROM runtime_settings WHERE key='bmx_group:4'").fetchone())
        self.assertTrue(await save(4,'средняя',actor_user_id=10,proposal_id=11))
        self.assertEqual(self.conn.execute("SELECT value FROM runtime_settings WHERE key='bmx_group:4'").fetchone()[0],'средняя')
        with self.assertRaises(ValueError):
            await save(4,'средняя',actor_user_id=10,proposal_id=11)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM audit_log WHERE action='set_bmx_group'").fetchone()[0],1)

    async def test_d04_skip_is_one_time_and_revokes_old_save(self):
        self.proposal(20,'старшая')
        save,skip=self.init_scope()
        await skip(actor_user_id=10,proposal_id=20)
        with self.assertRaisesRegex(ValueError,'BMX_GROUP_CONSENT_ALREADY_USED'):
            await save(4,'старшая',actor_user_id=10,proposal_id=20)
        self.assertEqual(self.conn.execute('SELECT count(*) FROM runtime_settings').fetchone()[0],0)
        self.assertEqual(self.conn.execute("SELECT action FROM audit_log").fetchone()[0],'skip_bmx_group')

    async def test_d04_foreign_actor_not_authorized(self):
        self.proposal(21,'средняя',confirmed_by=10)
        save,_=self.init_scope()
        with self.assertRaises(PermissionError):
            await save(4,'средняя',actor_user_id=99,proposal_id=21)


class TestPeriodEdit(DbFixture, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        self.conn.execute("INSERT INTO events VALUES(77,4,'2027-02-22','2027-02-28','vacation','active',NULL)")
        self.conn.execute("INSERT INTO events VALUES(78,4,'2027-05-20','2027-05-28','school_holiday','active',NULL)")
        self.conn.execute("INSERT INTO events VALUES(79,5,'2027-05-20','2027-05-28','vacation','active',NULL)")
        self.conn.commit()
        self.saved = []
        self.display = []
        self.active = None

    class Msg:
        chat = SimpleNamespace(id=55, type='private')
        def __init__(self, outer): self.outer=outer
        async def edit_text(self, text, **kw): self.outer.display.append(('edit',text,kw))
        async def answer(self, text, **kw): self.outer.display.append(('answer',text,kw))
    class Callback:
        from_user = SimpleNamespace(id=10)
        def __init__(self, outer, data):
            self.data=data
            self.message=TestPeriodEdit.Msg(outer)
            self.acks=[]
        async def answer(self, text=None, **kw): self.acks.append((text,kw))

    async def get_draft(self,*args): return self.active
    async def save_draft(self,*args): self.active=args[2].copy()
    async def clear_draft(self,*args): self.active=None
    async def cas_draft(self, _chat, _uid, draft):
        if self.active != draft:
            return False
        self.active=None
        return True
    async def create_session(self,**kwargs): self.saved.append(kwargs); return 100
    async def snapshot(self,**kw):
        row=self.conn.execute('SELECT category_key,event_date,end_date FROM events WHERE id=?',(kw['target_id'],)).fetchone()
        return dict(row) if row else None
    def scope(self):
        s={'connection':self.connection, 'authorized':lambda uid: uid==10,
           'settings':SimpleNamespace(allow_group_chats=False,family_timezone='Europe/Moscow'),
           'get_conversation_draft':self.get_draft,
           'set_conversation_draft':self.save_draft,
           'clear_conversation_draft':self.clear_draft,
           'clear_conversation_draft_if_current':self.cas_draft,
           'datetime':datetime,'date':date,'ZoneInfo':ZoneInfo,
           'manual_target_snapshot':self.snapshot,
           'create_manual_edit_session':self.create_session,
           '_manual_snapshot_text':lambda *args:'Расписание периода',
           'manual_edit_action_keyboard':lambda *args:'action-buttons',
           'draft_switch_keyboard':lambda token:'switch-buttons',
           'secrets': secrets,
           'set_manual_edit_status':lambda *args,**kw:None}
        opener=source_function('app/main.py','_open_period_editor',s)
        period=source_function('app/main.py','period_callback',s)
        switch=source_function('app/main.py','draft_switch_callback',s)
        return period,switch

    async def test_d03_discards_draft_and_opens_exact_selected_period(self):
        self.active={'kind':'group_schedule','source_text':'BMX original', 'source_inbox_id':111}
        period,switch=self.scope()
        cb=self.Callback(self,'period:edit_item:vacation:77')
        await period(cb)
        self.assertEqual(self.active['pending_switch_target'],'period_edit:vacation:77')
        self.assertEqual(self.active['source_text'],'BMX original')
        self.assertEqual(len(self.saved),0)
        click=self.Callback(self, 'draft:discard_and_switch:' + self.active['_action_token'])
        await switch(click)
        self.assertIsNone(self.active)
        self.assertEqual(len(self.saved),1)
        self.assertEqual(self.saved[0]['target_id'],77)
        self.assertTrue(any('Ручная правка периода' in text for _,text,_ in self.display))
        self.assertEqual(self.conn.execute('SELECT count(*) FROM events').fetchone()[0],3)

    async def test_d05_inactive_person_not_editable(self):
        period,_=self.scope()
        cb=self.Callback(self,'period:edit_item:vacation:79')
        await period(cb)
        self.assertEqual(self.saved,[])
        self.assertTrue(any(kw.get('show_alert') for _,kw in cb.acks))

    async def test_d06_wrong_category_or_legacy_button_refused(self):
        period,_=self.scope()
        cb=self.Callback(self,'period:edit_item:vacation:78')
        await period(cb)
        self.assertEqual(self.saved,[])
        cb2=self.Callback(self,'period:edit_item:77')
        await period(cb2)
        self.assertEqual(self.saved,[])
        self.assertTrue(any('устарела' in (text or '') for text,_ in cb2.acks))


class TestRelativeContextGrounding(unittest.IsolatedAsyncioTestCase):
    async def test_d07_grounded_relative_shift_ignores_ai_absolute_clock(self):
        from app.models import ExtractedIntent, IntentType, ProposalPayload
        import re
        async def norm(*args,**kwargs):return ('bmx','BMX')
        async def person_id(_):return 4
        async def target(*args):return ('template',9,'BMX · 17:30',[])
        async def snapshot(*args,**kwargs):return {'id':9,'start_time':'17:30','end_time':'19:00','override':None}
        scope={'re':re,'date':date,'normalize_category':norm,'person_id':person_id,
               '_resolve_edit_target':target,'_mutation_target_snapshot':snapshot,
               'IntentType':IntentType,'ProposalPayload':ProposalPayload,
               'category_key_for_value':lambda x:'bmx',
               'resolve_date_expression':lambda x: x if x and x.startswith('2026-') else None,
               'validate_time':lambda x:True,
               '_shifted_clock':lambda v,m:f'{(int(v[:2])*60+int(v[3:])+m)//60:02d}:{(int(v[:2])*60+int(v[3:])+m)%60:02d}',
               '_assert_valid_interval':lambda s,e:None}
        source_function('app/domain.py','relative_shift_minutes',scope)
        source_function('app/domain.py','_user_supplied_date_anchor',scope)
        source_function('app/domain.py','_explicit_weekdays_in_text',scope)
        source_function('app/domain.py','_effective_target_clocks',scope)
        build=source_function('app/domain.py','build_proposal',scope)
        ai_guess=ExtractedIntent(intent=IntentType.RESCHEDULE_EVENT,person='Тимур',title='BMX',
                                  date_expression='2026-10-23', start_time='22:00', end_time='23:00')
        result=await build(ai_guess,source_text='Перенеси BMX Тимура в пятницу на полчаса позже')
        self.assertEqual(result.validation_status,'NEEDS_CONFIRMATION')
        self.assertEqual((result.intent.start_time,result.intent.end_time),('18:00','19:30'))
        ungrounded=await build(ai_guess,source_text='у средней на полчаса позже')
        self.assertEqual(ungrounded.validation_status,'AMBIGUOUS')
        self.assertTrue(any('Укажите конкретный день' in n for n in ungrounded.validation_notes))
        async def ambiguous(*args):return (None,None,None,['Найдено несколько подходящих занятий'])
        scope['_resolve_edit_target']=ambiguous
        duplicate=await build(ai_guess,source_text='Перенеси BMX Тимура в пятницу на полчаса позже')
        self.assertEqual(duplicate.validation_status,'AMBIGUOUS')
        mismatch = ai_guess.model_copy(update={'date_expression':'2026-10-26'})
        scope['_resolve_edit_target']=target
        wrong_day=await build(mismatch,source_text='Перенеси BMX Тимура в пятницу на полчаса позже')
        self.assertEqual(wrong_day.validation_status,'AMBIGUOUS')
        self.assertTrue(any('не совпадает' in n for n in wrong_day.validation_notes))
