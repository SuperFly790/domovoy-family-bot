"""FIX4: true sqlite3 execution of selected production function bodies.
No installed runtime dependencies except pydantic required; never opens user's DB.
"""
from __future__ import annotations

import ast
from datetime import date
from pathlib import Path
import sqlite3
import unittest
from types import SimpleNamespace

from tests.test_v085_fix3_offline import DB, actual_domain_functions, event, batch
from app.models import ExtractedIntent, IntentType, ProposalPayload

ROOT = Path(__file__).resolve().parents[1]


class Fix4ReplaceGate(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db=DB()
        self.env=actual_domain_functions(self.db)

    async def asyncTearDown(self):
        self.db.raw.close()

    def add_event(self, start, end=None):
        return self.db.raw.execute(
            "INSERT INTO events(person_id,category,category_key,title,event_date,end_date,status) VALUES(1,'BMX','bmx','BMX',?,?,'active')",
            (start,end),
        ).lastrowid

    async def test_old_replace_without_scope_is_rejected(self):
        eid=self.add_event('2026-10-20')
        candidate=batch([event('2026-10-20')])
        with self.assertRaisesRegex(ValueError,'предварительный просмотр'):
            await self.env['_apply_batch_replace_scope_tx'](self.db,candidate,9,1001)
        self.assertEqual(self.db.raw.execute('SELECT status FROM events WHERE id=?',(eid,)).fetchone()[0],'active')

    async def test_old_replace_with_counts_but_no_hash_is_rejected(self):
        self.add_event('2026-10-20')
        candidate=batch([event('2026-10-20')], scope={'events':1,'templates':0})
        with self.assertRaisesRegex(ValueError,'предварительный просмотр'):
            await self.env['_apply_batch_replace_scope_tx'](self.db,candidate,9,1001)

    async def test_existing_multiday_partial_overlap_is_blocked_before_commit(self):
        eid=self.add_event('2026-10-10','2026-10-20')
        candidate=batch([event('2026-10-15','2026-10-16')])
        impact=await self.env['batch_replace_impact'](candidate)
        self.assertTrue(impact['blocked'])
        self.assertIn('выходящих за выбранный период',impact['summary'])
        with self.assertRaisesRegex(ValueError,'многодневных'):
            await self.env['_apply_batch_replace_scope_tx'](self.db,candidate,9,1001)
        self.assertEqual(self.db.raw.execute('SELECT status FROM events WHERE id=?',(eid,)).fetchone()[0],'active')

    async def test_existing_multiday_inside_window_can_replace(self):
        eid=self.add_event('2026-10-15','2026-10-16')
        candidate=batch([event('2026-10-14','2026-10-18')])
        impact=await self.env['batch_replace_impact'](candidate)
        self.assertFalse(impact.get('blocked',False))
        self.assertEqual(impact['events'],1)
        candidate.replacement_scope=impact
        await self.env['_apply_batch_replace_scope_tx'](self.db,candidate,9,1001)
        self.assertEqual(self.db.raw.execute('SELECT status FROM events WHERE id=?',(eid,)).fetchone()[0],'superseded')

    async def test_moved_in_from_outside_window_is_blocked(self):
        tid=self.db.raw.execute('''INSERT INTO schedule_templates
          (person_id,category,category_key,title,weekday,start_time,end_time)
          VALUES(1,'BMX','bmx','BMX',0,'15:00','16:00')''').lastrowid
        self.db.raw.execute('''INSERT INTO overrides(template_id,original_date,action,new_date)
          VALUES(?,'2026-10-19','move','2026-10-21')''',(tid,))
        candidate=batch([event('2026-10-21')])
        impact=await self.env['batch_replace_impact'](candidate)
        self.assertTrue(impact['blocked'])
        self.assertIn('перенесено',impact['summary'])
        self.assertEqual(self.db.raw.execute('SELECT action FROM overrides').fetchone()[0],'move')

    async def test_moved_outside_does_not_block_unrelated_window(self):
        tid=self.db.raw.execute('''INSERT INTO schedule_templates
          (person_id,category,category_key,title,weekday,start_time,end_time)
          VALUES(1,'BMX','bmx','BMX',0,'15:00','16:00')''').lastrowid
        self.db.raw.execute('''INSERT INTO overrides(template_id,original_date,action,new_date)
          VALUES(?,'2026-10-19','move','2026-10-25')''',(tid,))
        candidate=batch([event('2026-10-21')])
        impact=await self.env['batch_replace_impact'](candidate)
        self.assertFalse(impact.get('blocked',False))

class Fix4EventMove(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db=DB()
        self.env=actual_domain_functions(self.db)
        async def find_template(*args, **kwargs):
            return None
        self.env['_find_template_tx']=find_template
        self.eid=self.db.raw.execute('''INSERT INTO events(person_id,category,category_key,title,
           event_date,start_time,end_time,status) VALUES(1,'BMX','bmx','BMX','2026-10-20',
           '16:00','17:00','active')''').lastrowid

    async def asyncTearDown(self):
        self.db.raw.close()

    def move(self,start,end=None):
        return ProposalPayload(intent=ExtractedIntent(intent=IntentType.RESCHEDULE_EVENT,
          person='Тимур',category='BMX',start_time=start,end_time=end),
          resolved_date='2026-10-20',resolved_end_date='2026-10-22',validation_status='SAFE',
          target_type='event',target_id=self.eid)

    async def test_new_start_past_old_end_rejected(self):
        with self.assertRaisesRegex(ValueError,'Время окончания'):
            await self.env['_apply_payload_tx'](self.db,self.move('18:00'),9,1001)
        row=self.db.raw.execute('SELECT start_time,end_time,event_date FROM events WHERE id=?',(self.eid,)).fetchone()
        self.assertEqual(tuple(row),('16:00','17:00','2026-10-20'))

    async def test_valid_time_change_moves(self):
        await self.env['_apply_payload_tx'](self.db,self.move('18:00','19:00'),9,1001)
        row=self.db.raw.execute('SELECT start_time,end_time,event_date FROM events WHERE id=?',(self.eid,)).fetchone()
        self.assertEqual(tuple(row),('18:00','19:00','2026-10-22'))


class Fix4Unicode(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Read actual standalone production implementation, not a reimplementation.
        tree=ast.parse((ROOT/'app/categories.py').read_text('utf8'))
        names={'_category_fold','category_key_for_value'}
        functions=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in names]
        cls.ns={}
        import re, unicodedata
        source=next(n for n in tree.body if isinstance(n,ast.AnnAssign)
                    and isinstance(n.target,ast.Name) and n.target.id=='DEFAULT_CATEGORIES')
        cls.ns.update(re=re,unicodedata=unicodedata,
                      DEFAULT_CATEGORIES=ast.literal_eval(source.value))
        exec(compile(ast.fix_missing_locations(ast.Module(body=functions,type_ignores=[])),str(ROOT/'app/categories.py'),'exec'),cls.ns)

    def test_nfd_decomposed_y_matches_family_category(self):
        text='Семеи\u0306ное'
        self.assertEqual(self.ns['category_key_for_value'](text),'family')

    def test_yo_and_e_share_fold(self):
        self.assertEqual(self.ns['_category_fold']('Ёлка'),self.ns['_category_fold']('елка'))

    def test_unrelated_seminar_is_not_family(self):
        self.assertEqual(self.ns['category_key_for_value']('семинар'),'other')

    def test_alias_casing(self):
        self.assertEqual(self.ns['category_key_for_value']('ШКОЛА'),'school')


if __name__=='__main__':
    unittest.main()

class Fix4CategoryDb(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db=DB()
        self.db.raw.executescript('''
          CREATE TABLE categories(category_key TEXT PRIMARY KEY,display_name TEXT);
          CREATE TABLE category_aliases(alias TEXT PRIMARY KEY,category_key TEXT);
          INSERT INTO categories VALUES('school','Школа');
          INSERT INTO categories VALUES('family','Семейное');
          INSERT INTO categories VALUES('custom_hello','Ёлка');
          INSERT INTO category_aliases VALUES('школа','school');
          INSERT INTO category_aliases VALUES('семейное','family');
          INSERT INTO category_aliases VALUES('ёлка','custom_hello');
        ''')
        self.db.raw.execute('INSERT INTO events(person_id,category,category_key,title,event_date) VALUES(1,?,?,?,?)',
                            ('ШКОЛА',None,'Математика','2026-10-20'))
        self.db.raw.execute('INSERT INTO schedule_templates(person_id,category,category_key,title,weekday) VALUES(1,?,?,?,1)',
                            ('е\u0308лка',None,'Праздник'))
        src=(ROOT/'app/categories.py').read_text('utf8'); tree=ast.parse(src)
        funcs=[n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))
               and n.name in {'_category_fold','category_key_for_value','_normalize_with_db'}]
        anns=next(n for n in tree.body if isinstance(n,ast.AnnAssign)
                  and isinstance(n.target,ast.Name) and n.target.id=='DEFAULT_CATEGORIES')
        import re,unicodedata
        self.ns={'re':re,'unicodedata':unicodedata,'DEFAULT_CATEGORIES':ast.literal_eval(anns.value)}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[ast.ImportFrom(module='__future__',names=[ast.alias(name='annotations')],level=0),*funcs],type_ignores=[])),src,'exec'),self.ns)

    async def asyncTearDown(self):
        self.db.raw.close()

    async def test_normalize_nfd_category_alias_with_real_sqlite(self):
        key, display = await self.ns['_normalize_with_db'](self.db,'Семеи\u0306ное',None,False)
        self.assertEqual((key,display),('family','Семейное'))

    async def test_no_substring_match_for_start_in_startap(self):
        key, display = await self.ns['_normalize_with_db'](self.db,'стартап',None,False)
        self.assertEqual(key,'other')

    async def test_backfill_without_ascii_nocase(self):
        from contextlib import asynccontextmanager
        @asynccontextmanager
        async def connection():
            yield self.db
        src=(ROOT/'app/db.py').read_text('utf8'); tree=ast.parse(src)
        fn=next(n for n in tree.body if isinstance(n,ast.AsyncFunctionDef) and n.name=='backfill_category_keys')
        module=ast.Module(body=[ast.ImportFrom(module='__future__',names=[ast.alias(name='annotations')],level=0),fn],type_ignores=[])
        import sys,types
        # Execute production function with only its internal category import stubbed.
        # More than one test can use this independent function with no runtime DB.
        fake=types.ModuleType('app.categories')
        fake._category_fold=self.ns['_category_fold']
        fake.category_key_for_value=self.ns['category_key_for_value']
        saved=sys.modules.get('app.categories')
        sys.modules['app.categories']=fake
        try:
            env={'connection':connection,'__name__':'app.db','__package__':'app'}
            exec(compile(ast.fix_missing_locations(module),src,'exec'),env)
            await env['backfill_category_keys']()
        finally:
            if saved is None:sys.modules.pop('app.categories',None)
            else:sys.modules['app.categories']=saved
        keys=[r[0] for r in self.db.raw.execute('SELECT category_key FROM events').fetchall()]
        self.assertEqual(keys,['school'])
        keys=[r[0] for r in self.db.raw.execute('SELECT category_key FROM schedule_templates').fetchall()]
        self.assertEqual(keys,['custom_hello'])
