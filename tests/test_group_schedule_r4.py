"""R4 adversarial behavior tests: parsing completeness, temporal bounds and dedup.

Uses actual parsing and actual SQL insert coroutine (with a minimal async DB
adapter). No live Telegram, no cloud network, no production DB modifications.
"""
from __future__ import annotations
import ast
from datetime import datetime
from zoneinfo import ZoneInfo
import logging
import re
import sqlite3
import unittest
from pathlib import Path
from types import SimpleNamespace
from app.group_schedule import (
    analyze_group_schedule, has_calendar_bounds, looks_like_multigroup,
    select_slots, MAX_GROUP_SOURCE_CHARS,
)
from app.models import IntentType
from app.categories import category_key_for_value
from tests.test_group_schedule_r3 import AsyncDb

ROOT=Path(__file__).resolve().parents[1]


class ParserR4(unittest.TestCase):
    def test_time_before_group_is_not_silently_dropped(self):
        r=analyze_group_schedule('Пт 17:30-19:00 Средняя группа','средняя')
        self.assertEqual([(s.weekday,s.start,s.end) for s in r.slots],[(4,'17:30','19:00')])
        self.assertEqual(r.unresolved,[])

    def test_joint_groups_are_both_eligible(self):
        s='Пт: Средняя/старшая группа 17:30-19:00 BMX'
        self.assertEqual(len(select_slots(s,'средняя')),1)
        self.assertEqual(len(select_slots(s,'старшая')),1)
        self.assertEqual(len(select_slots(s,'младшая')),0)

    def test_incomplete_interval_rejects_entire_group_import(self):
        s='Пт: Средняя группа 17:30-19:00 BMX\nСб: Средняя группа 10:30-12:00 BMX\nВс Средняя группа 10:00-12 BMX'
        r=analyze_group_schedule(s,'средняя')
        self.assertEqual(len(r.slots),2)
        self.assertTrue(any('Строка 3' in x for x in r.unresolved))

    def test_interval_without_group_cannot_be_ignored(self):
        s='Пт: Средняя группа 17:30-19:00 BMX\nСб 10:00-12:00 BMX'
        r=analyze_group_schedule(s,'средняя')
        self.assertEqual(len(r.slots),1)
        self.assertTrue(any('не указана группа' in x for x in r.unresolved))

    def test_unanchored_day_for_selected_group_rejected(self):
        r=analyze_group_schedule('Средняя группа 17:30-19:00 BMX','средняя')
        self.assertTrue(any('не указан день' in x for x in r.unresolved))

    def test_month_false_positives_are_not_bounds(self):
        for s in ('17.30-19.00','ул. Маяковского','тренер Мартин',
                  'Пятница: Средняя группа 17.30-19.00 BMX'):
            self.assertFalse(has_calendar_bounds(s),s)

    def test_actual_bounds_are_detected(self):
        for s in ('на лето','до конца четверти','семестр','С 01.09 занятия',
                  'в сентябре 2026','2026–2027','на каникулах'):
            self.assertTrue(has_calendar_bounds(s),s)

    def test_dated_day_header_kept_for_fail_closed(self):
        for s in ('Пятница 01.09:\nСредняя группа 17:30-19:00 BMX',
                  'Пт 01.09 Средняя группа 17:30-19:00 BMX'):
            r=analyze_group_schedule(s,'средняя')
            self.assertTrue(has_calendar_bounds(r.calendar_source),s)

    def test_other_sport_does_not_route_as_bmx(self):
        s='Расписание бассейн:\nПт Младшая группа 17:00-18:00\nСредняя группа 18:00-19:00'
        self.assertFalse(looks_like_multigroup(s))
        self.assertTrue(looks_like_multigroup(s,hint='Расписание BMX'))

    def test_original_egor_acceptance(self):
        s=('Пятница:\nМладшая группа 16:00-17:30 BMX\n'
           'Средняя группа 17:30-19:00 BMX\nСтаршая группа 17:30-19:00 BMX\n'
           'Суббота:\nМладшая группа 9:00-10:30 BMX\n'
           'Средняя группа 10:30-12:00\nBMX+ОФП\nСтаршая группа 10:30-12:00 BMX+ОФП\n'
           'Воскресенье Спортивный комплекс:\nВсе группы 10:00-12:00 BMX')
        r=analyze_group_schedule(s,'средняя')
        self.assertEqual(r.unresolved,[])
        self.assertEqual([(x.weekday,x.start,x.end) for x in r.slots],
                         [(4,'17:30','19:00'),(5,'10:30','12:00'),(6,'10:00','12:00')])
        self.assertEqual(r.slots[1].title,'BMX+ОФП')
        self.assertEqual(r.slots[2].location,'Спортивный комплекс')

class AsyncCursor:
    def __init__(self,c):self.c=c
    async def fetchone(self):return self.c.fetchone()
    async def fetchall(self):return self.c.fetchall()
    @property
    def lastrowid(self):return self.c.lastrowid

class RecorderDB(AsyncDb):
    async def execute(self,sql,params=()):return AsyncCursor(self.raw.execute(sql,params))

class DuplicateR4(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tree=ast.parse((ROOT/'app/domain.py').read_text(encoding='utf-8'))
        fn=next(x for x in tree.body if isinstance(x,ast.AsyncFunctionDef) and x.name=='_apply_payload_tx')
        code=compile(ast.fix_missing_locations(ast.Module(body=[
            ast.ImportFrom(module='__future__',names=[ast.alias(name='annotations')],level=0),fn
        ],type_ignores=[])), '<domain-actual>', 'exec')
        async def person(name,db=None):return 7
        async def normalize(category,title=None,create_unknown=False,db=None):return ('bmx','BMX')
        async def audit(db,*args,**kwargs):
            await db.execute('INSERT INTO test_audit(value) VALUES(?)',('inserted',))
        self.db=RecorderDB()
        self.db.raw.execute('CREATE TABLE test_audit(value TEXT)')
        self.scope=dict(get_settings=lambda:SimpleNamespace(family_timezone='Europe/Moscow'),
            person_id=person,normalize_category=normalize,IntentType=IntentType,datetime=datetime,ZoneInfo=ZoneInfo,category_key_for_value=category_key_for_value,
            _weekdays=lambda intent:[intent.weekday],insert_audit_tx=audit,__name__='test')
        exec(code,self.scope)
    async def asyncTearDown(self):self.db.raw.close()
    def payload(self,weekday=4,title='BMX',start='17:30',end='19:00',valid_from=None,sequence_no=None):
        intent=SimpleNamespace(intent=IntentType.CREATE_RECURRING,person='Тимур',weekday=weekday,
            category='BMX',title=title,start_time=start,end_time=end,sequence_no=sequence_no,
            location=None,notes=None)
        return SimpleNamespace(validation_status='SAFE',intent=intent,
                               resolved_date=valid_from,resolved_valid_until=None)

    async def test_renamed_title_and_different_bounds_do_not_repeat_same_bmx_slot(self):
        create=self.scope['_apply_payload_tx']
        await create(self.db,self.payload(),1,7)
        for candidate in (self.payload(title='БМХ',sequence_no=2),
                          self.payload(valid_from='2026-10-13',title='BMX+ОФП')):
            with self.assertRaisesRegex(ValueError,'уже существует|частично пересекается'):
                await create(self.db,candidate,2,7)
        self.assertEqual(self.db.raw.execute('SELECT count(*) FROM schedule_templates').fetchone()[0],1)

    async def test_mixed_batch_rolls_back_first_new_insert_after_duplicate(self):
        create=self.scope['_apply_payload_tx']
        await create(self.db,self.payload(weekday=5),1,7)
        self.db.raw.commit()
        try:
            await self.db.execute('BEGIN IMMEDIATE')
            await create(self.db,self.payload(weekday=4),2,7)
            with self.assertRaises(ValueError):
                await create(self.db,self.payload(weekday=5),2,7)
        finally:
            self.db.raw.rollback()
        rows=self.db.raw.execute('SELECT weekday FROM schedule_templates').fetchall()
        self.assertEqual([tuple(row) for row in rows],[(5,)])
        self.assertEqual(self.db.raw.execute('SELECT count(*) FROM test_audit').fetchone()[0],1)

class MainR4(unittest.TestCase):
    def test_duplicate_user_message_and_no_silent_replace(self):
        main=(ROOT/'app/main.py').read_text(encoding='utf-8')
        self.assertIn('Такая тренировка уже есть в календаре',main)
        self.assertIn("meta.get('import_mode') == 'replace'",main)
        self.assertIn('report.unresolved',main)
        self.assertIn('analyze_group_schedule(source, group)',main)

if __name__=='__main__':unittest.main()
