"""Offline, dependency-free regression checks for the 0.8.10 *candidate*.

Not a substitute for real aiogram/aiosqlite, Windows CI and Telegram E2E.
"""
from __future__ import annotations

import ast
import asyncio
from contextlib import asynccontextmanager
from datetime import date
from enum import Enum
import importlib.util
from pathlib import Path
import re
import sqlite3
from types import SimpleNamespace
import unittest

ROOT=Path(__file__).resolve().parents[1]


def load_safety():
    spec=importlib.util.spec_from_file_location('_duty_safety_offline',ROOT/'app/duty_safety.py')
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_functions(file, names, namespace):
    tree=ast.parse((ROOT/file).read_text(encoding='utf-8'))
    keep=[n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name in names]
    code=compile(ast.Module(body=keep,type_ignores=[]),str(file),'exec')
    exec(code,namespace)
    assert {n.name for n in keep}==set(names)
    return namespace


class TestDutySafety(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s=load_safety()

    def test_word_forms(self):
        for src in ('дежурство','ДЕЖУРСТВА','дежурит','дежурят','дежурю','дежурила','дежурил','дежурный'):
            with self.subTest(src=src):
                self.assertTrue(self.s.is_duty_text(src))

    def test_two_people_are_not_one(self):
        names=self.s.named_people('Сережа и Оля дежурят 27.10',['Оля','Серёжа','Сергей'])
        self.assertEqual(names,{'Оля','Серёжа'})
        self.assertTrue(self.s.text_safety_issue('Сережа и Оля дежурят 27.10',['Оля','Серёжа']))
        self.assertEqual(self.s.named_people('У Сергея дежурство',['Серёжа','Сергей']),{'Сергей'})

    def test_do_not_infer_owner(self):
        self.assertEqual(self.s.named_people('Дежурство завтра',['Оля','Серёжа']),set())

    def test_overnight_not_silently_saved(self):
        for t in ('Оля 25.10 дежурство 08:00-08:00',
                  'Оля 25.10 дежурство 20:00-08:00 следующего дня',
                  'Дежурство Оли на сутки'):
            with self.subTest(t=t):
                self.assertIsNotNone(self.s.text_safety_issue(t,['Оля']))
        self.assertIsNone(self.s.text_safety_issue('Дежурство Оли 25.10 08:00-18:00',['Оля']))

    def test_proposal_guards(self):
        s=self.s
        good=dict(category_key='duty',intent_name='create_event',start_time='08:00',end_time='18:00',
                  start_date='2026-10-25',end_date=None,source_text='Оля дежурит 25.10 08:00–18:00')
        self.assertIsNone(s.proposal_issue(**good))
        for delta in ({'end_date':'2026-10-26'}, {'end_time':None}, {'end_time':'07:00'},):
            if delta=={'end_time':None}:
                # Does not invent a missing end, but MUST reject dropping a source second time.
                pass
            self.assertIsNotNone(s.proposal_issue(**(good|delta)))
        self.assertIsNotNone(s.proposal_issue(**(good|{'intent_name':'create_recurring'})))

    def test_mass_clear_blocked(self):
        for text in ('Удали все дежурства Оли', 'Удали дежурства Оли'):
            self.assertIsNotNone(self.s.text_safety_issue(text,['Оля']))
        self.assertIsNone(self.s.text_safety_issue('Удали дежурство Оли завтра',['Оля']))

    def test_recurring_and_ambiguous_dotted_interval_blocked(self):
        for text in ('Оля дежурит каждый понедельник', 'Дежурство Оли 08.00–18.00'):
            self.assertIsNotNone(self.s.text_safety_issue(text,['Оля']))


class TestRouterOffline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        s=load_safety()
        class Intent(Enum):
            QUERY_WEEK='query_week'
            QUERY_AGENDA='query_agenda'
            QUERY_CHANGES='query_changes'
            QUERY_HOLIDAYS='query_holidays'
            QUERY_NEXT_ACTIVITY='query_next_activity'
            CREATE_EVENT='create_event'
        ctx={'re':re,'Any':object,'IntentType':Intent,'ExtractedIntent':SimpleNamespace,
             'fold':s.fold,'named_people':s.named_people,'is_duty_text':s.is_duty_text,
             'time_pairs':s.time_pairs,
             'DEFAULT_CATEGORIES':{'duty':('Дежурство',['дежурство','дежурства','дежурит','дежурят','дежурю'])},
             'WEEKDAY_WORDS':{0:('понедельник',),1:('вторник',),2:('среда',),3:('четверг',),4:('пятница',),5:('суббота',),6:('воскресенье',)}}
        load_functions('app/intent_router.py',{'_name_forms','_find_person','fast_query_intent',
                        '_extract_time','_matched_category_alias','_category_from_text',
                        '_extract_single_date_expression','fast_single_event_intent'},ctx)
        cls.ctx=ctx

    def test_week_is_filtered(self):
        intent=self.ctx['fast_query_intent']('Какие дежурства у Оли на неделе?',['Оля','Серёжа'])
        self.assertEqual(intent.intent.value,'query_week')
        self.assertEqual(intent.category,'Дежурство')
        self.assertEqual(intent.person,'Оля')

    def test_add_same_day_interval(self):
        intent=self.ctx['fast_single_event_intent']('Оля дежурит завтра с 08:00 до 18:00',['Оля'])
        self.assertEqual(intent.intent.value,'create_event')
        self.assertEqual((intent.start_time,intent.end_time),('08:00','18:00'))
        self.assertEqual(intent.category,'Дежурство')
        self.assertEqual(intent.person,'Оля')

    def test_genitive_alexey(self):
        intent=self.ctx['fast_single_event_intent']('У Сергея дежурство 25.10',['Серёжа','Сергей'])
        self.assertEqual(intent.person,'Сергей')


class AsyncCursor:
    def __init__(self,c):self.c=c
    async def fetchone(self):return self.c.fetchone()
    async def fetchall(self):return self.c.fetchall()

class AsyncDB:
    def __init__(self,c):self.c=c
    async def execute(self,q,values=()):return AsyncCursor(self.c.execute(q,values))
    async def commit(self):self.c.commit()
    async def rollback(self):self.c.rollback()


class TestCategoryPreflight(unittest.TestCase):
    def run_seed(self, conflict=False):
        conn=sqlite3.connect(':memory:',isolation_level=None)
        conn.row_factory=sqlite3.Row
        conn.execute('CREATE TABLE categories(category_key TEXT PRIMARY KEY,display_name TEXT UNIQUE COLLATE NOCASE,is_system INTEGER)')
        conn.execute('CREATE TABLE category_aliases(alias TEXT PRIMARY KEY COLLATE NOCASE,category_key TEXT)')
        if conflict:
            conn.execute("INSERT INTO categories VALUES ('custom_duty','Дежурство',0)")
            conn.execute("INSERT INTO category_aliases VALUES ('дежурство','custom_duty')")
        @asynccontextmanager
        async def connection():yield AsyncDB(conn)
        s=load_safety()
        ctx={'connection':connection,'_category_fold':s.fold,
             'DEFAULT_CATEGORIES':{'duty':('Дежурство',['дежурство','дежурит']),
                                   'other':('Другое',['другое'])}}
        load_functions('app/categories.py',{'seed_categories'},ctx)
        try:
            if conflict:
                with self.assertRaisesRegex(ValueError,'DUTY_CATEGORY_CONFLICT'):
                    asyncio.run(ctx['seed_categories']())
                self.assertEqual(conn.execute('SELECT COUNT(*) FROM categories').fetchone()[0],1)
                self.assertIsNone(conn.execute('SELECT * FROM categories WHERE category_key="duty"').fetchone())
            else:
                asyncio.run(ctx['seed_categories']())
                self.assertEqual(conn.execute('SELECT display_name FROM categories WHERE category_key="duty"').fetchone()[0],'Дежурство')
                self.assertEqual(conn.execute('SELECT category_key FROM category_aliases WHERE alias="дежурит"').fetchone()[0],'duty')
        finally:
            conn.close()

    def test_seed_without_conflicts(self):self.run_seed(False)
    def test_seed_conflict_rolls_back(self):self.run_seed(True)


if __name__=='__main__':unittest.main()
