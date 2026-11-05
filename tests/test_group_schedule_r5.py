"""Adversarial R5 regressions from independent R4 external audit.

Offline, source-grounded; never claim real Telegram/DeepSeek/Windows acceptance.
"""
from __future__ import annotations
import ast
from datetime import datetime
from zoneinfo import ZoneInfo
import re
import unittest
from pathlib import Path
from types import SimpleNamespace
from app.group_schedule import (
    analyze_group_schedule, has_calendar_bounds,
    looks_like_multigroup, looks_like_unclassified_multigroup,
)
from app.models import IntentType
from app.categories import category_key_for_value
from tests.test_group_schedule_r4 import RecorderDB

ROOT=Path(__file__).resolve().parents[1]

class TimeAccountingR5(unittest.TestCase):
    def test_unicode_minus_and_spoken_range_are_both_imported(self):
        src=('Пятница: Средняя группа 17:30-19:00 BMX\n'
             'Суббота: Средняя группа 10:30−12:00 BMX+ОФП\n'
             'Воскр.: Средняя группа с 10:00 по 12:00 BMX')
        rep=analyze_group_schedule(src,'средняя')
        self.assertEqual(rep.unresolved,[])
        self.assertEqual([(s.weekday,s.start,s.end) for s in rep.slots],
                         [(4,'17:30','19:00'),(5,'10:30','12:00'),(6,'10:00','12:00')])

    def test_other_separators_and_compact_range(self):
        for expression in ('17:30‑19:00','17:30‒19:00','17:30~19:00',
                           '1730-1900','17:30 по 19:00'):
            rep=analyze_group_schedule('Пт: Средняя группа '+expression+' BMX','средняя')
            self.assertEqual(rep.unresolved,[],expression)
            self.assertEqual([(s.start,s.end) for s in rep.slots],[('17:30','19:00')],expression)

    def test_two_intervals_in_one_line_block_all(self):
        rep=analyze_group_schedule('Пт: Средняя группа 17:30-19:00, 19:30-20:30 BMX','средняя')
        self.assertFalse(rep.slots)
        self.assertEqual(len(rep.unresolved),1)
        self.assertIn('несколько интервалов',rep.unresolved[0])

    def test_docx_pipe_multiple_groups_recovered_with_provenance(self):
        src='Пт: Средняя группа 17:30-19:00 | Старшая группа 17:30-19:00 BMX'
        for group in ('средняя','старшая'):
            rep=analyze_group_schedule(src,group)
            self.assertEqual(rep.unresolved,[],group)
            self.assertEqual([(s.weekday,s.start,s.end) for s in rep.slots],[(4,'17:30','19:00')])

    def test_pipe_two_intervals_without_two_labels_is_unresolved(self):
        src='Пт: Средняя группа 17:30-19:00 | 19:30-20:30 BMX'
        rep=analyze_group_schedule(src,'средняя')
        self.assertTrue(rep.unresolved)
        self.assertFalse(rep.slots)

    def test_group_not_inherited_from_timed_row(self):
        src='Пт: Младшая группа 16:00-17:30 BMX\n17:30-19:00 BMX'
        for group in ('младшая','средняя'):
            rep=analyze_group_schedule(src,group)
            self.assertEqual(len(rep.unresolved),1,group)
            self.assertIn('не указана группа',rep.unresolved[0])

    def test_header_only_group_is_inherited_for_one_timed_row(self):
        src='Пт:\nСредняя группа\n17:30-19:00 BMX\n18:00-19:00 BMX'
        rep=analyze_group_schedule(src,'средняя')
        self.assertEqual(len(rep.slots),1)
        self.assertTrue(rep.unresolved)

    def test_place_before_range_and_group_retained(self):
        src='Воскресенье Спортивный комплекс 10:00-12:00 Все группы BMX'
        rep=analyze_group_schedule(src,'средняя')
        self.assertEqual(rep.unresolved,[])
        self.assertEqual(rep.slots[0].location,'Спортивный комплекс')

    def test_single_clock_is_unresolved_and_not_false_date(self):
        src='Пт:\nСредняя группа 12.05\nBMX'
        rep=analyze_group_schedule(src,'средняя')
        self.assertTrue(rep.unresolved)
        self.assertFalse(has_calendar_bounds(rep.calendar_source))

    def test_actual_dates_still_fail_closed(self):
        for s in ('17.10.2026','С 01.09 занятия',
                  'Пт 01.09 Средняя группа 17:30-19:00 BMX'):
            self.assertTrue(has_calendar_bounds(s),s)

    def test_unsupported_or_incomplete_time_must_be_unresolved(self):
        for s in ('10:00-12','в 17:30','10:00−12'):
            rep=analyze_group_schedule('Пт: Средняя группа '+s+' BMX','средняя')
            self.assertTrue(rep.unresolved,s)

    def test_unclassified_group_schedule_must_not_enter_generic_ai(self):
        s='Расписание бассейн:\nПт Младшая группа 17:00-18:00\nСредняя группа 18:00-19:00'
        self.assertFalse(looks_like_multigroup(s))
        self.assertTrue(looks_like_unclassified_multigroup(s))
        main=(ROOT/'app/main.py').read_text(encoding='utf-8')
        self.assertIn('looks_like_unclassified_multigroup(source, hint=instruction)',main)
        self.assertIn('Ничего не записано',main)

    def test_compiles_time_regex(self):
        # An external report described the escaped hyphen in [: . \\-] as a
        # compile error; prove this assertion is not true for Python re.
        self.assertIsNotNone(re.compile(r'[:.\-]').search('-'))

class LegacyBMXR5(unittest.IsolatedAsyncioTestCase):
    async def test_legacy_missing_category_key_detected(self):
        tree=ast.parse((ROOT/'app/domain.py').read_text(encoding='utf-8'))
        fn=next(x for x in tree.body if isinstance(x,ast.AsyncFunctionDef) and x.name=='_apply_payload_tx')
        code=compile(ast.fix_missing_locations(ast.Module(body=[
            ast.ImportFrom(module='__future__',names=[ast.alias(name='annotations')],level=0),fn
        ],type_ignores=[])),'<domain-r5>','exec')
        async def pid(name,db=None):return 7
        async def norm(category,title=None,create_unknown=False,db=None):return ('bmx','BMX')
        async def audit(*args,**kwargs):pass
        scope={'get_settings':lambda:SimpleNamespace(family_timezone='Europe/Moscow'),
               'person_id':pid,'normalize_category':norm,'IntentType':IntentType, 'datetime':datetime, 'ZoneInfo':ZoneInfo, 'category_key_for_value':category_key_for_value,
               '_weekdays':lambda x:[4],'insert_audit_tx':audit,'__name__':'test'}
        exec(code,scope)
        db=RecorderDB()
        try:
            for category,active,blocks in [('BMX',1,True),('БМХ',1,True),('BMX',0,False)]:
                db.raw.execute('DELETE FROM schedule_templates')
                db.raw.execute("""INSERT INTO schedule_templates(person_id,weekday,category,category_key,title,start_time,end_time,active)
                                  VALUES(7,4,?,NULL,'Training','17:30','19:00',?)""",(category,active))
                intent=SimpleNamespace(intent=IntentType.CREATE_RECURRING,person='Тимур',weekday=4,
                                       category='BMX',title='BMX',start_time='17:30',end_time='19:00',
                                       sequence_no=None,location=None,notes=None)
                payload=SimpleNamespace(validation_status='SAFE',intent=intent,
                                        resolved_date=None,resolved_valid_until=None)
                if blocks:
                    with self.assertRaisesRegex(ValueError,'уже существует'):
                        await scope['_apply_payload_tx'](db,payload,9,7)
                else:
                    await scope['_apply_payload_tx'](db,payload,9,7)
        finally:
            db.raw.close()
