"""Real FIX3 domain function bodies exercised against an isolated sqlite3 fixture.

Offline stdlib-only test to cover core replace invariants when app dependencies
are not installed. Full scripts.verify remains required on Windows and in CI.
"""
import ast
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
import importlib.util
import json
from pathlib import Path
import sqlite3
import unittest
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location('replace_scope_for_tests', ROOT / 'app/replace_scope.py')
_replace = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_replace)


class Cursor:
    def __init__(self, cursor): self.cursor = cursor
    async def fetchall(self): return self.cursor.fetchall()
    async def fetchone(self): return self.cursor.fetchone()
    @property
    def lastrowid(self): return self.cursor.lastrowid


class DB:
    def __init__(self):
        self.raw = sqlite3.connect(':memory:')
        self.raw.row_factory = sqlite3.Row
        self.raw.executescript('''
          CREATE TABLE people(id INTEGER PRIMARY KEY,name TEXT);
          INSERT INTO people(id,name) VALUES(1,'Тимур');
          CREATE TABLE events(id INTEGER PRIMARY KEY,person_id INTEGER,category TEXT,
             category_key TEXT,title TEXT,event_date TEXT,end_date TEXT,start_time TEXT,
             end_time TEXT,sequence_no INTEGER,timezone TEXT,location TEXT,notes TEXT,
             source TEXT,status TEXT NOT NULL DEFAULT 'active',deleted_at TEXT,closed_by INTEGER,
             updated_at TEXT);
          CREATE TABLE schedule_templates(id INTEGER PRIMARY KEY,person_id INTEGER,
             category TEXT,category_key TEXT,title TEXT,weekday INTEGER,week_parity TEXT DEFAULT 'all',
             start_time TEXT,end_time TEXT,sequence_no INTEGER,valid_from TEXT,valid_until TEXT,
             timezone TEXT,suspend_on_school_holiday INTEGER DEFAULT 0,source TEXT,
             active INTEGER DEFAULT 1,closed_by INTEGER,updated_at TEXT);
          CREATE TABLE overrides(template_id INTEGER,original_date TEXT,action TEXT,
             new_date TEXT,new_start_time TEXT,new_end_time TEXT,title_override TEXT,
             location_override TEXT,category_override TEXT,source TEXT,
             UNIQUE(template_id,original_date));
        ''')
    async def execute(self, sql, params=()): return Cursor(self.raw.execute(sql, params))
    async def rollback(self): self.raw.rollback()
    async def commit(self): self.raw.commit()


def ns_for(db):
    async def person_id(name, db=None):
        return 1 if name and name.strip().casefold() == 'тимур' else None
    async def normalize_category(raw, title=None, create_unknown=False, db=None):
        return ('bmx', 'BMX') if (raw or '').casefold() == 'bmx' else ('english', 'Английский')
    async def insert_audit_tx(*args, **kwargs): return None
    @asynccontextmanager
    async def connection(): yield db
    from app.models import IntentType
    return dict(Any=Any, date=date, datetime=datetime, timedelta=timedelta, ZoneInfo=ZoneInfo,
                json=json, __import__=__import__, hashlib=__import__('hashlib'),
                get_settings=lambda: SimpleNamespace(family_timezone='Europe/Moscow'),
                person_id=person_id, connection=connection, normalize_category=normalize_category,
                insert_audit_tx=insert_audit_tx, category_key_for_value=lambda raw: 'bmx' if 'bmx' in str(raw).casefold() else 'english',
                replacement_window=_replace.replacement_window,
                template_occurrences=_replace.template_occurrences,
                IntentType=IntentType, validate_time=lambda x: True,
                _weekdays=lambda intent: sorted(set(intent.weekdays + ([intent.weekday] if intent.weekday is not None else []))))


def actual_domain_functions(db):
    names = {'_replace_plan_tx', '_replace_impact_from_plan', 'batch_replace_impact',
             '_apply_batch_replace_scope_tx', '_assert_valid_interval', '_apply_payload_tx', '_public_event_snapshot'}
    tree = ast.parse((ROOT / 'app/domain.py').read_text(encoding='utf-8'))
    nodes = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names]
    assert len(nodes) == len(names), names - {node.name for node in nodes}
    env = ns_for(db)
    exec(compile(ast.fix_missing_locations(ast.Module(body=[ast.ImportFrom(module='__future__',names=[ast.alias(name='annotations')],level=0),*nodes],type_ignores=[])),
                 str(ROOT/'app/domain.py'),'exec'),env)
    return env


def event(start, end=None):
    return SimpleNamespace(resolved_date=start, resolved_end_date=end,
                           intent=SimpleNamespace(intent=SimpleNamespace(value='create_event'),
                                                  person='Тимур',category='BMX',title='BMX'))


def batch(items, scope=None):
    return SimpleNamespace(items=items, import_mode='replace', category_key='bmx',
                           replacement_scope=scope or {})


class Fix3ReplaceOffline(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = DB()
        self.env = actual_domain_functions(self.db)
    async def asyncTearDown(self): self.db.raw.close()
    def template(self, weekday, *, parity='all', valid_from=None, valid_until=None):
        return self.db.raw.execute('''INSERT INTO schedule_templates
           (person_id,category,category_key,title,weekday,week_parity,valid_from,valid_until)
           VALUES(1,'BMX','bmx','BMX',?,?,?,?)''', (weekday,parity,valid_from,valid_until)).lastrowid
    def old_event(self, on):
        return self.db.raw.execute('''INSERT INTO events
           (person_id,category,category_key,title,event_date) VALUES(1,'BMX','bmx','BMX',?)''', (on,)).lastrowid

    async def test_multiday_window_and_event_replacement(self):
        ev = self.old_event('2026-10-22')
        self.template(2)  # Wednesday in the new interval
        payload = batch([event('2026-10-20','2026-10-25')])
        impact = await self.env['batch_replace_impact'](payload)
        self.assertEqual((impact['date_from'],impact['date_to']),('2026-10-20','2026-10-25'))
        self.assertEqual((impact['events'],impact['templates'],impact['occurrences']),(1,1,1))
        payload.replacement_scope = impact
        await self.env['_apply_batch_replace_scope_tx'](self.db,payload,9,1001)
        self.assertEqual(self.db.raw.execute('SELECT status FROM events WHERE id=?',(ev,)).fetchone()[0],'superseded')
        self.assertEqual(self.db.raw.execute('SELECT original_date FROM overrides').fetchone()[0],'2026-10-21')

    async def test_parity_and_validity_not_counted_on_absent_day(self):
        self.template(0,parity='even',valid_from='2026-10-22')
        payload=batch([event('2026-10-20','2026-10-21')])
        impact=await self.env['batch_replace_impact'](payload)
        self.assertEqual((impact['templates'],impact['occurrences']),(0,0))
        payload.replacement_scope = impact  # FIX4 requires a frozen preview.
        await self.env['_apply_batch_replace_scope_tx'](self.db,payload,9,1001)
        self.assertEqual(self.db.raw.execute('SELECT COUNT(*) FROM overrides').fetchone()[0],0)

    async def test_changed_selection_requires_new_preview(self):
        self.old_event('2026-10-20')
        payload=batch([event('2026-10-20')])
        payload.replacement_scope=await self.env['batch_replace_impact'](payload)
        self.old_event('2026-10-20')
        with self.assertRaisesRegex(ValueError,'новый предварительный просмотр'):
            await self.env['_apply_batch_replace_scope_tx'](self.db,payload,9,1001)
        self.assertEqual(self.db.raw.execute("SELECT COUNT(*) FROM events WHERE status='active'").fetchone()[0],2)

    async def test_modify_or_move_override_requires_manual_resolution(self):
        tid=self.template(1)
        self.db.raw.execute("INSERT INTO overrides(template_id,original_date,action) VALUES(?,'2026-10-20','move')",(tid,))
        payload=batch([event('2026-10-20')])
        impact=await self.env['batch_replace_impact'](payload)
        self.assertTrue(impact['blocked'])
        with self.assertRaisesRegex(ValueError,'вручную изменённых'):
            await self.env['_apply_batch_replace_scope_tx'](self.db,payload,9,1001)

    async def test_unbounded_replace_explicitly_warns_about_future(self):
        self.template(1,valid_from='2027-01-01')
        recurring=SimpleNamespace(intent=SimpleNamespace(intent=SimpleNamespace(value='create_recurring'),person='Тимур',category='BMX',title='BMX'),
                                  resolved_date='2026-10-20',resolved_end_date=None)
        impact=await self.env['batch_replace_impact'](batch([recurring]))
        self.assertIn('будущие',impact['summary'])


class Fix3MutationOffline(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = DB()
        self.env = actual_domain_functions(self.db)
        async def find_template(db, person, category, original_date):
            row = self.db.raw.execute('SELECT * FROM schedule_templates LIMIT 1').fetchone()
            return dict(row) if row else None
        self.env['_find_template_tx'] = find_template
    async def asyncTearDown(self): self.db.raw.close()

    def payload(self, kind, **kwargs):
        from app.models import ExtractedIntent, IntentType, ProposalPayload
        intent = ExtractedIntent(intent=getattr(IntentType,kind), person='Тимур', category=kwargs.pop('category','BMX'),
                                 title=kwargs.pop('title',None), location=kwargs.pop('location',None),
                                 start_time=kwargs.pop('start_time',None),end_time=kwargs.pop('end_time',None),
                                 weekday=kwargs.pop('weekday',None))
        return ProposalPayload(intent=intent, resolved_date=kwargs.pop('original_date','2026-10-20'),
                               resolved_end_date=kwargs.pop('new_date',None),
                               validation_status='SAFE',target_type=kwargs.pop('target_type',None),
                               target_id=kwargs.pop('target_id',None))

    def template(self):
        return self.db.raw.execute('''INSERT INTO schedule_templates
          (person_id,category,category_key,title,weekday,start_time,end_time,timezone)
          VALUES(1,'BMX','bmx','BMX',1,'17:30','19:00','Europe/Moscow')''').lastrowid

    async def test_double_move_preserves_explicit_no_end_location_and_start(self):
        tid=self.template()
        self.db.raw.execute('''INSERT INTO overrides
          (template_id,original_date,action,new_start_time,new_end_time,location_override)
          VALUES(?,'2026-10-20','modify','16:40','','Трек')''',(tid,))
        for new_date in ('2026-10-21','2026-10-22'):
            payload=self.payload('RESCHEDULE_EVENT',new_date=new_date,target_type='template',target_id=tid)
            await self.env['_apply_payload_tx'](self.db,payload,9,1001)
        row=self.db.raw.execute('SELECT * FROM overrides WHERE template_id=?',(tid,)).fetchone()
        self.assertEqual((row['action'],row['new_date'],row['new_start_time'],row['new_end_time'],row['location_override']),
                         ('move','2026-10-22','16:40','','Трек'))

    async def test_text_location_edit_keeps_override_times(self):
        tid=self.template()
        self.db.raw.execute('''INSERT INTO overrides
          (template_id,original_date,action,new_start_time,new_end_time)
          VALUES(?,'2026-10-20','modify','16:40','')''',(tid,))
        payload=self.payload('EDIT_SCHEDULE_ITEM',location='Кабинет 315',target_type='template',target_id=tid)
        await self.env['_apply_payload_tx'](self.db,payload,9,1001)
        row=self.db.raw.execute('SELECT * FROM overrides WHERE template_id=?',(tid,)).fetchone()
        self.assertEqual((row['new_start_time'],row['new_end_time'],row['location_override']),
                         ('16:40','','Кабинет 315'))

    async def test_new_start_after_existing_end_is_rejected(self):
        tid=self.template()
        payload=self.payload('EDIT_SCHEDULE_ITEM',start_time='20:00',target_type='template',target_id=tid)
        with self.assertRaisesRegex(ValueError,'Время окончания'):
            await self.env['_apply_payload_tx'](self.db,payload,9,1001)
        self.assertEqual(self.db.raw.execute('SELECT COUNT(*) FROM overrides').fetchone()[0],0)

    async def test_add_same_event_twice_skips_second(self):
        payload=self.payload('CREATE_EVENT',title='BMX',start_time='17:30',end_time='19:00')
        first=await self.env['_apply_payload_tx'](self.db,payload,9,1001,skip_existing=True)
        second=await self.env['_apply_payload_tx'](self.db,payload,10,1001,skip_existing=True)
        self.assertEqual((len(first),len(second)),(1,0))
        self.assertEqual(self.db.raw.execute('SELECT COUNT(*) FROM events').fetchone()[0],1)

    async def test_cyrillic_title_casefold_idempotence(self):
        payload=self.payload('CREATE_RECURRING',category='Английский',title='Английский',weekday=1,
                             start_time='15:00',end_time='16:00')
        first=await self.env['_apply_payload_tx'](self.db,payload,9,1001,skip_existing=True)
        other=self.payload('CREATE_RECURRING',category='Английский',title='английский',weekday=1,
                           start_time='15:00',end_time='16:00')
        second=await self.env['_apply_payload_tx'](self.db,other,10,1001,skip_existing=True)
        self.assertEqual((len(first),len(second)),(1,0))
        self.assertEqual(self.db.raw.execute('SELECT COUNT(*) FROM schedule_templates').fetchone()[0],1)



class Fix3Rules(unittest.TestCase):
    def test_range_includes_last_day(self):
        self.assertEqual(_replace.replacement_window([event('2026-10-20','2026-10-25')]),
                         (date(2026,10,20),date(2026,10,25)))
    def test_invalid_end_is_rejected(self):
        with self.assertRaises(ValueError):
            _replace.replacement_window([event('2026-10-25','2026-10-20')])
    def test_parity_and_validity(self):
        t={'weekday':0,'valid_from':'2026-10-20','valid_until':'2026-10-26','week_parity':'even'}
        self.assertEqual(_replace.template_occurrences(t,date(2026,10,19),date(2026,10,27)),[date(2026,10,26)])


if __name__ == '__main__': unittest.main()
