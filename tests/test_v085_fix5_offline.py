"""FIX5 stdlib sqlite3 regression tests executing actual production function bodies.

No Telegram, network, production database or missing runtime dependencies used.
Not a replacement for full scripts.verify and Windows acceptance.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
import unittest
from typing import Any

from app.models import ExtractedIntent, IntentType, ProposalPayload
from app.duty_safety import is_duty_text, proposal_issue
from tests.test_v085_fix3_offline import DB, Cursor, actual_domain_functions
Cursor.rowcount = property(lambda self: self.cursor.rowcount)  # fixture parity with aiosqlite

ROOT = Path(__file__).resolve().parents[1]


def load_functions(relative_path, names, env):
    if relative_path == 'app/domain.py' and 'build_proposal' in names:
        env.setdefault('is_duty_text', is_duty_text)
        env.setdefault('proposal_issue', proposal_issue)
    path=ROOT / relative_path
    tree=ast.parse(path.read_text('utf8'))
    nodes=[n for n in tree.body if isinstance(n, (ast.FunctionDef,ast.AsyncFunctionDef)) and n.name in names]
    assert len(nodes)==len(names), (relative_path, names-{x.name for x in nodes})
    exec(compile(ast.fix_missing_locations(ast.Module(body=[ast.ImportFrom(module='__future__', names=[ast.alias(name='annotations')],level=0), *nodes],type_ignores=[])),str(path),'exec'),env)
    return env


class Fix5Fixture(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db=DB()
        self.db.raw.executescript('''
        ALTER TABLE people ADD COLUMN active INTEGER NOT NULL DEFAULT 1;
        ALTER TABLE people ADD COLUMN name_key TEXT;
        UPDATE people SET name_key='тимур' WHERE id=1;
        CREATE TABLE holiday_periods(scope TEXT,start_date TEXT,end_date TEXT);
        CREATE TABLE manual_edit_sessions(id INTEGER PRIMARY KEY,chat_id INTEGER,user_id INTEGER,
          person_id INTEGER,target_type TEXT,target_id INTEGER,target_date TEXT,status TEXT,
          pending_json TEXT,pending_field TEXT,expires_at TEXT);
        ''')
        self.db.raw.isolation_level=None
        @asynccontextmanager
        async def connection():
            yield self.db
        self.connection=connection
        async def insert_audit_tx(*args,**kwargs):
            pass
        async def person_id(name,db=None):
            return 1 if name and name.casefold() == 'тимур' else None
        self.env=dict(date=date,datetime=datetime,timedelta=timedelta,json=json,Any=Any,
                      __name__='app.db',__package__='app',asynccontextmanager=asynccontextmanager,
                      connection=connection,insert_audit_tx=insert_audit_tx,
                      get_settings=lambda: SimpleNamespace(legacy_holiday_suppression=False,
                                                           family_timezone='Europe/Moscow',
                                                           ai_edit_v0811_enabled=False),
                      category_key_for_value=lambda cat: 'bmx' if (cat or '').casefold() == 'bmx' else 'other',
                      person_id=person_id)
        # Load real AgendaItem dataclass from the production AST.
        agenda_tree=ast.parse((ROOT/'app/agenda.py').read_text('utf8'))
        agenda_cls=next(n for n in agenda_tree.body if isinstance(n,ast.ClassDef) and n.name=='AgendaItem')
        self.env['dataclass']=dataclass
        exec(compile(ast.fix_missing_locations(ast.Module(body=[ast.ImportFrom(module='__future__',names=[ast.alias(name='annotations')],level=0),agenda_cls],type_ignores=[])),str(ROOT/'app/agenda.py'),'exec'),self.env)
        load_functions('app/agenda.py', {'_date_in_range','_parity_matches','_use_calendar_db','agenda_for_date'},self.env)
        async def holidays(*args,**kw): return set()
        async def is_holiday(*args,**kw): return False
        self.env['_school_holiday_person_ids']=holidays
        self.env['_is_school_holiday']=is_holiday
        load_functions('app/db.py', {'manual_target_snapshot','apply_manual_edit_atomic'},self.env)
        self.domain=actual_domain_functions(self.db)
        # Both finder functions run their actual production bodies, including parity SQL.
        self.domain.update(self.env)
        self.domain['IntentType']=IntentType
        import re
        self.domain['re']=re
        self.domain['_DATE_WORDS']=set()
        load_functions('app/domain.py', {'_find_template_tx','_resolve_edit_target',
                                           '_ru_stem_token','_reference_stems','_title_matches_reference'},self.domain)

    async def asyncTearDown(self):
        self.db.raw.close()

    def template(self,weekday=1,parity='all',frm=None,to=None,start='17:30',end='19:00'):
        return self.db.raw.execute('''INSERT INTO schedule_templates
          (person_id,category,category_key,title,weekday,week_parity,start_time,end_time,
           valid_from,valid_until,active) VALUES(1,'BMX','bmx','BMX',?,?,?,?,?,?,1)''',
          (weekday,parity,start,end,frm,to)).lastrowid

    def session(self,tid,original, pending=None):
        return self.db.raw.execute('''INSERT INTO manual_edit_sessions
          (chat_id,user_id,person_id,target_type,target_id,target_date,status,pending_json,expires_at)
          VALUES(1,11,1,'template',?,?,'await_confirm',?,datetime('now','+30 minutes'))''',
          (tid,original,json.dumps(pending) if pending else None)).lastrowid

    async def test_edit_moved_occurrence_preserves_move_and_custom_time(self):
        tid=self.template()
        self.db.raw.execute('''INSERT INTO overrides(template_id,original_date,action,new_date,
          new_start_time,new_end_time,location_override)
          VALUES(?,'2026-10-20','move','2026-10-21','16:40','','Старый трек')''',(tid,))
        items=await self.env['agenda_for_date'](date(2026,10,21),'Тимур')
        matches=[i for i in items if i.source_type=='template' and i.source_id==tid]
        self.assertEqual(len(matches),1)
        self.assertEqual(matches[0].original_date,'2026-10-20')
        self.assertEqual(matches[0].end_time,None)
        snap=await self.env['manual_target_snapshot'](target_type='template',target_id=tid,
                              target_date='2026-10-20',person_id_value=1)
        self.assertEqual(snap['display_date'],'2026-10-21')
        self.assertEqual(snap['start_time'],'16:40')
        sid=self.session(tid,'2026-10-20',{'location':'Новый трек'})
        await self.env['apply_manual_edit_atomic'](sid,chat_id=1,user_id=11)
        row=self.db.raw.execute('SELECT * FROM overrides WHERE template_id=?',(tid,)).fetchone()
        self.assertEqual((row['original_date'],row['action'],row['new_date']),
                         ('2026-10-20','move','2026-10-21'))
        self.assertEqual((row['new_start_time'],row['new_end_time'],row['location_override']),
                         ('16:40','','Новый трек'))
        self.assertEqual(self.db.raw.execute('SELECT COUNT(*) FROM overrides').fetchone()[0],1)
        updated=await self.env['agenda_for_date'](date(2026,10,21),'Тимур')
        self.assertEqual((updated[0].start_time,updated[0].end_time,updated[0].location),
                         ('16:40',None,'Новый трек'))
        original=await self.env['agenda_for_date'](date(2026,10,20),'Тимур')
        self.assertEqual([i for i in original if i.source_id==tid],[])

    async def test_delete_moved_occurrence_cancels_origin_without_ghost(self):
        tid=self.template()
        self.db.raw.execute('''INSERT INTO overrides(template_id,original_date,action,new_date)
          VALUES(?,'2026-10-20','move','2026-10-21')''',(tid,))
        sid=self.session(tid,'2026-10-20')
        await self.env['apply_manual_edit_atomic'](sid,chat_id=1,user_id=11,action='delete_occurrence')
        row=self.db.raw.execute('SELECT * FROM overrides WHERE template_id=?',(tid,)).fetchone()
        self.assertEqual((row['action'],row['new_date']),('cancel',None))
        self.assertEqual(self.db.raw.execute('SELECT COUNT(*) FROM overrides').fetchone()[0],1)
        self.assertFalse([i for i in await self.env['agenda_for_date'](date(2026,10,21),'Тимур') if i.source_id==tid])
        self.assertFalse([i for i in await self.env['agenda_for_date'](date(2026,10,20),'Тимур') if i.source_id==tid])

    async def test_keyboard_carries_original_date_for_moved_items(self):
        tid=self.template()
        self.db.raw.execute('''INSERT INTO overrides(template_id,original_date,action,new_date)
          VALUES(?,'2026-10-20','move','2026-10-21')''',(tid,))
        class Button:
            def __init__(self,**kwargs): self.__dict__.update(kwargs)
        class Markup:
            def __init__(self,**kwargs): self.__dict__.update(kwargs)
        async def person_name_by_id(pid): return 'Тимур' if pid==1 else None
        env={'InlineKeyboardButton':Button,'InlineKeyboardMarkup':Markup,
             'person_name_by_id':person_name_by_id,'agenda_for_date':self.env['agenda_for_date'],
             'category_label_with_icon':lambda cat:'🚴 BMX'}
        load_functions('app/main.py',{'manual_edit_items_keyboard'},env)
        keyboard=await env['manual_edit_items_keyboard'](1,date(2026,10,21))
        buttons=[r[0] for r in keyboard.inline_keyboard]
        self.assertIn(f'medit:i:1:20261021:t:{tid}:20261020', [b.callback_data for b in buttons])
        self.assertTrue(all(len(b.callback_data.encode())<=64 for b in buttons))

    async def test_same_template_normal_and_moved_in_are_distinct_buttons(self):
        tid=self.template()
        self.db.raw.execute('''INSERT INTO overrides(template_id,original_date,action,new_date)
          VALUES(?,'2026-10-20','move','2026-10-27')''',(tid,))
        items=[i for i in await self.env['agenda_for_date'](date(2026,10,27),'Тимур')
               if i.source_type=='template' and i.source_id==tid]
        self.assertEqual(len(items),2)
        self.assertEqual({i.original_date for i in items},{'2026-10-20','2026-10-27'})
        class Button:
            def __init__(self,**kwargs): self.__dict__.update(kwargs)
        class Markup:
            def __init__(self,**kwargs): self.__dict__.update(kwargs)
        async def person_name_by_id(pid): return 'Тимур'
        env={'InlineKeyboardButton':Button,'InlineKeyboardMarkup':Markup,
             'person_name_by_id':person_name_by_id,'agenda_for_date':self.env['agenda_for_date'],
             'category_label_with_icon':lambda cat:'🚴 BMX'}
        load_functions('app/main.py',{'manual_edit_items_keyboard'},env)
        keyboard=await env['manual_edit_items_keyboard'](1,date(2026,10,27))
        ids=[r[0].callback_data for r in keyboard.inline_keyboard if r[0].callback_data.startswith('medit:i:')]
        self.assertEqual(len(set(ids)),2)
        self.assertIn(f'medit:i:1:20261027:t:{tid}:20261020',ids)
        self.assertIn(f'medit:i:1:20261027:t:{tid}:20261027',ids)

    async def test_build_proposal_rejects_reversed_time_in_preview(self):
        async def normalize_category(cat,title=None,create_unknown=False): return 'bmx','BMX'
        async def person_id(name): return 1
        env={'date':date,'datetime':datetime,'ZoneInfo':__import__('zoneinfo').ZoneInfo,
             'normalize_category':normalize_category,'person_id':person_id,
             'resolve_date_expression':lambda x:x,
             'category_key_for_value':self.env['category_key_for_value'],
             'validate_time':lambda value:True,
             '_weekdays':lambda intent:intent.weekdays,'IntentType':IntentType,
             'get_settings':self.env['get_settings'],
             'ProposalPayload':ProposalPayload}
        load_functions('app/domain.py',{'build_proposal'},env)
        intent=ExtractedIntent(intent=IntentType.CREATE_EVENT,person='Тимур',category='BMX',
                               date_expression='2026-10-20',start_time='18:00',end_time='17:00')
        proposal=await env['build_proposal'](intent)
        self.assertEqual(proposal.validation_status,'REJECT')

    async def test_week_parity_finders_select_only_occurring_week(self):
        even=self.template(weekday=0,parity='even',start='17:00')
        odd=self.template(weekday=0,parity='odd',start='17:00')
        # ISO 2026-10-19 = week 43 (odd); 2026-10-26 = week 44 (even).
        row=await self.domain['_find_template_tx'](self.db,'Тимур','BMX','2026-10-19')
        self.assertEqual(row['id'],odd)
        row2=await self.domain['_find_template_tx'](self.db,'Тимур','BMX','2026-10-26')
        self.assertEqual(row2['id'],even)
        intent=ExtractedIntent(intent=IntentType.EDIT_SCHEDULE_ITEM,person='Тимур',
                               category='BMX',original_reference='BMX')
        typ,ident,summary,errors=await self.domain['_resolve_edit_target'](intent,'2026-10-19')
        self.assertEqual((typ,ident,errors),('template',odd,[]))

    async def test_manual_snapshot_rejects_wrong_week_parity(self):
        even=self.template(weekday=0,parity='even')
        self.assertIsNone(await self.env['manual_target_snapshot'](
            target_type='template',target_id=even,target_date='2026-10-19',person_id_value=1))
        sid=self.session(even,'2026-10-19',{'location':'Fake'})
        with self.assertRaisesRegex(ValueError,'выберите день заново'):
            await self.env['apply_manual_edit_atomic'](sid,chat_id=1,user_id=11)

    async def test_bmx_unbounded_import_starts_today_and_ignores_expired_series(self):
        self.template(weekday=1,frm='2020-09-01',to='2020-09-30')
        self.domain['get_settings']=lambda: SimpleNamespace(family_timezone='Europe/Moscow')
        async def normalize_category(raw,title=None,db=None,create_unknown=False): return 'bmx','BMX'
        self.domain['normalize_category']=normalize_category
        self.domain['person_id']=self.env['person_id']
        self.domain['category_key_for_value']=self.env['category_key_for_value']
        self.domain['_weekdays']=lambda intent: intent.weekdays
        self.domain['insert_audit_tx']=self.env['insert_audit_tx']
        payload=ProposalPayload(intent=ExtractedIntent(intent=IntentType.CREATE_RECURRING,
          person='Тимур',category='BMX',title='BMX',weekdays=[1],start_time='17:30',end_time='19:00'),
          validation_status='SAFE')
        inserted=await self.domain['_apply_payload_tx'](self.db,payload,9,11,skip_existing=True)
        self.assertEqual(len(inserted),1)
        row=self.db.raw.execute('SELECT valid_from FROM schedule_templates ORDER BY id DESC LIMIT 1').fetchone()
        self.assertIsNotNone(row[0])
        self.assertGreater(row[0],'2020-09-30')
        self.assertEqual(await self.domain['_apply_payload_tx'](self.db,payload,9,11,skip_existing=True),[])

    async def test_legacy_cyrillic_vmh_alias_is_bmx(self):
        # Verify real production category normalizer, including visual typo ВМХ.
        from pathlib import Path
        import re,unicodedata
        tree=ast.parse((ROOT/'app/categories.py').read_text('utf8'))
        entries=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in
                 {'_category_fold','category_key_for_value'}]
        defaults=next(n for n in tree.body if isinstance(n,ast.AnnAssign) and
                      isinstance(n.target,ast.Name) and n.target.id=='DEFAULT_CATEGORIES')
        env={'re':re,'unicodedata':unicodedata,'DEFAULT_CATEGORIES':ast.literal_eval(defaults.value)}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[ast.ImportFrom(module='__future__',names=[ast.alias(name='annotations')],level=0),*entries],type_ignores=[])),str(ROOT/'app/categories.py'),'exec'),env)
        for label in ('BMX','bmx','БМХ','бмх','ВМХ','вмх'):
            self.assertEqual(env['category_key_for_value'](label),'bmx')

    async def test_bmx_dedup_disjoint_and_covered_seasons(self):
        self.template(weekday=1,frm='2026-09-01',to='2026-09-30')
        self.domain['get_settings']=lambda: SimpleNamespace(family_timezone='Europe/Moscow')
        async def normalize_category(raw,title=None,db=None,create_unknown=False): return 'bmx','BMX'
        self.domain['normalize_category']=normalize_category
        self.domain['person_id']=self.env['person_id']
        self.domain['category_key_for_value']=self.env['category_key_for_value']
        self.domain['_weekdays']=lambda intent: intent.weekdays
        self.domain['insert_audit_tx']=self.env['insert_audit_tx']
        payload=ProposalPayload(intent=ExtractedIntent(intent=IntentType.CREATE_RECURRING,
          person='Тимур',category='BMX',title='BMX',weekdays=[1],start_time='17:30',end_time='19:00'),
          resolved_date='2026-10-01',resolved_valid_until='2026-10-31',validation_status='SAFE')
        created=await self.domain['_apply_payload_tx'](self.db,payload,9,11,skip_existing=True)
        self.assertEqual(len(created),1)
        self.assertEqual(self.db.raw.execute('SELECT COUNT(*) FROM schedule_templates').fetchone()[0],2)
        # Same slot in fully covered month must skip.
        again=await self.domain['_apply_payload_tx'](self.db,payload,9,11,skip_existing=True)
        self.assertEqual(again,[])
        # Partial overlap with existing October season must fail closed, not duplicate.
        overlap=payload.model_copy(update={'resolved_date':'2026-10-15','resolved_valid_until':'2026-11-15'})
        with self.assertRaisesRegex(ValueError,'частично пересекается'):
            await self.domain['_apply_payload_tx'](self.db,overlap,9,11,skip_existing=True)
        self.assertEqual(self.db.raw.execute('SELECT COUNT(*) FROM schedule_templates').fetchone()[0],2)


if __name__=='__main__':
    unittest.main()
