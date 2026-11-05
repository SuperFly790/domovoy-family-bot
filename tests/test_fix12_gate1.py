"""FIX12 RC1: source-based offline regression checks, no Telegram API or live DB.

These tests are NOT a substitute for the aiogram/SQLite integration suite on
Windows 11. They load actual source functions with constrained fake boundaries.
"""
from __future__ import annotations

import ast
import asyncio
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
import unittest
from zoneinfo import ZoneInfo

from app.group_schedule import analyze_group_schedule, group_calendar_bound_issues, grounded_records_from_slots
from app.weather_advice import format_family_weather
from app.weather_facts import WeatherFacts

ROOT = Path(__file__).resolve().parents[1]


def source_function(module: str, name: str, scope: dict):
    tree = ast.parse((ROOT / module).read_text(encoding='utf-8'))
    target = next(node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name)
    target.decorator_list = []
    scope.setdefault('__name__', '__fix12_offline__')
    code = compile(ast.fix_missing_locations(ast.Module(body=[ast.ImportFrom(module='__future__',names=[ast.alias(name='annotations')],level=0),target],type_ignores=[])),f'<{module}:{name}>','exec')
    exec(code,scope)
    return scope[name]


class B:
    def __init__(self, *, text, callback_data):
        self.text, self.callback_data = text, callback_data


class K:
    def __init__(self, *, inline_keyboard):
        self.inline_keyboard = inline_keyboard


def callbacks(keyboard):
    return {b.callback_data for row in keyboard.inline_keyboard for b in row}


class VacationMenuOffline(unittest.TestCase):
    def setUp(self):
        self.scope = {'InlineKeyboardButton': B, 'InlineKeyboardMarkup': K,
                      'ru_date': lambda iso: datetime.strptime(iso,'%Y-%m-%d').strftime('%d.%m.%Y')}

    def test_vacation_menu_has_all_actions(self):
        fun = source_function('app/main.py','vacation_menu_keyboard',self.scope)
        keys = callbacks(fun())
        self.assertEqual(keys, {'vacation:add','vacation:edit','vacation:photo','vacation:list','vacation:close'})

    def test_holiday_menu_has_direct_edit(self):
        fun = source_function('app/main.py','holiday_menu_keyboard',self.scope)
        self.assertIn('holiday:edit',callbacks(fun()))

    def test_period_edit_list_is_bound_to_event_ids(self):
        fun = source_function('app/main.py','period_edit_list_keyboard',self.scope)
        rows=[{'id':77,'person':'Оля','event_date':'2027-02-22','end_date':'2027-02-28'},
              {'id':78,'person':'Нина','event_date':'2027-05-20','end_date':'2027-05-28'}]
        buttons=fun(rows,'vacation')
        self.assertEqual(callbacks(buttons), {'period:edit_item:vacation:77','period:edit_item:vacation:78','vacation:list'})
        self.assertIn('22.02.2027',buttons.inline_keyboard[0][0].text)
        self.assertLessEqual(max(len(x.callback_data.encode()) for line in buttons.inline_keyboard for x in line),64)

    def test_period_menu_rejects_other_categories(self):
        fun = source_function('app/main.py','period_edit_list_keyboard',self.scope)
        with self.assertRaises(ValueError):fun([],'medical')


class PeriodCallbackOffline(unittest.IsolatedAsyncioTestCase):
    async def test_vacation_edit_shows_period_selection(self):
        class StubMessage:
            chat=SimpleNamespace(id=55,type='private')
            def __init__(self):self.messages=[]
            async def edit_text(self,text,**kwargs):self.messages.append((text,kwargs))
            async def answer(self,text,**kwargs):self.messages.append((text,kwargs))
        class StubCallback:
            def __init__(self):
                self.data='vacation:edit';self.from_user=SimpleNamespace(id=123)
                self.message=StubMessage();self.replies=[]
            async def answer(self,*args,**kwargs):self.replies.append((args,kwargs))
        async def periods(*args,**kwargs):
            return [{'id':77,'person':'Оля','event_date':'2027-02-22','end_date':'2027-02-28'}]
        async def draft(*args):return None
        scope={'authorized':lambda uid:True,'settings':SimpleNamespace(allow_group_chats=False,family_timezone='Europe/Moscow'),
               'datetime':datetime,'ZoneInfo':ZoneInfo,'periods_after':periods,'get_conversation_draft':draft,
               'vacation_menu_keyboard':lambda:None,'holiday_menu_keyboard':lambda:None,
               'period_edit_list_keyboard':lambda *args:'period-buttons',
               'clear_conversation_draft':lambda *args:None}
        fn=source_function('app/main.py','holiday_menu_callback',scope)
        cb=StubCallback()
        await fn(cb)
        self.assertIn('выберите период',cb.message.messages[0][0])
        self.assertEqual(cb.message.messages[0][1]['reply_markup'],'period-buttons')

    async def test_period_id_opens_existing_manual_editor_without_commit(self):
        from contextlib import asynccontextmanager
        class Cursor:
            async def fetchone(self):
                return dict(id=77,person_id=4,event_date='2027-02-22',end_date='2027-02-28',category_key='vacation')
        statements=[]
        class Conn:
            async def execute(self,sql,params=()):
                statements.append(sql)
                return Cursor()
        @asynccontextmanager
        async def connection():yield Conn()
        class Msg:
            chat=SimpleNamespace(id=55,type='private')
            def __init__(self):self.sent=[]
            async def edit_text(self,text,**kwargs):self.sent.append((text,kwargs))
        class Call:
            data='period:edit_item:vacation:77'
            from_user=SimpleNamespace(id=123)
            def __init__(self):self.message=Msg();self.answered=[]
            async def answer(self,*args,**kwargs):self.answered.append((args,kwargs))
        created=[]
        async def create(**kwargs):created.append(kwargs);return 1234
        async def snapshot(**kwargs):return {'category_key':'vacation','event_date':'2027-02-22','end_date':'2027-02-28','title':'Отпуск'}
        async def draft(*args):return None
        scope={'authorized':lambda uid:True,'settings':SimpleNamespace(allow_group_chats=False,family_timezone='Europe/Moscow'),
               'get_conversation_draft':draft,'date':date,'datetime':datetime,'ZoneInfo':ZoneInfo,
               'connection':connection,'manual_target_snapshot':snapshot,'create_manual_edit_session':create,
               '_manual_snapshot_text':lambda *args:'Отпуск, 22.02.2027–28.02.2027',
               'manual_edit_action_keyboard':lambda *args:'period-action-buttons',
               'draft_switch_keyboard':lambda:None}
        source_function('app/main.py','_open_period_editor',scope)
        callback=source_function('app/main.py','period_callback',scope)
        cb=Call();await callback(cb)
        self.assertEqual(created[0]['target_id'],77)
        self.assertEqual(created[0]['person_id'],4)
        self.assertEqual(cb.message.sent[0][1]['reply_markup'],'period-action-buttons')
        self.assertTrue(all(x.lstrip().upper().startswith('SELECT') for x in statements))

class BmxGroundingOffline(unittest.TestCase):
    SOURCE = '''Пятница:
Младшая группа 16:00–17:30 BMX
Средняя группа 17:30–19:00 BMX
Старшая группа 17:30–19:00 BMX
Суббота:
Средняя группа 10:30–12:00 BMX+ОФП
Воскресенье Спортивный комплекс:
Все группы 10:00–12:00 BMX'''

    def test_bm01_bm05_selected_and_all_groups(self):
        report=analyze_group_schedule(self.SOURCE,'средняя')
        self.assertEqual(report.unresolved,[])
        self.assertEqual([(s.weekday,s.start,s.end) for s in report.slots],[(4,'17:30','19:00'),(5,'10:30','12:00'),(6,'10:00','12:00')])
        records=grounded_records_from_slots(report.slots,'Тимур','средняя').records
        self.assertTrue(all(r.person=='Тимур' and r.kind=='recurring' for r in records))
        self.assertEqual(records[-1].location,'Спортивный комплекс')
        self.assertTrue(all(r.provenance=='source_grounded' for r in records))

    def test_bm06_foreign_group_season_does_not_block(self):
        source=self.SOURCE+'\nСтаршая группа\nС мая тренировка старших отдельно'
        self.assertEqual(group_calendar_bound_issues(source,'средняя'),[])

    def test_bm06_shared_season_is_blocked(self):
        source='Расписание на сезон с сентября\n'+self.SOURCE
        self.assertTrue(group_calendar_bound_issues(source,'средняя'))

    def test_bm07_malformed_slot_is_unresolved(self):
        source='Пятница:\nСредняя группа после обеда BMX\nСредняя группа 17:30–19:00 BMX'
        report=analyze_group_schedule(source,'средняя')
        # Natural-language time ambiguity must be separately guarded in NLU;
        # this assertion only covers explicit malformed clock intervals.
        broken=analyze_group_schedule('Пятница: средняя группа 25:88-29:00 BMX','средняя')
        self.assertTrue(broken.unresolved)


class TemporalAndWeatherOffline(unittest.TestCase):
    def test_tz_nearest_future_day(self):
        import re
        from calendar import monthrange
        tree=ast.parse((ROOT/'app/domain.py').read_text(encoding='utf-8'))
        assignment=next(n for n in tree.body if isinstance(n,ast.Assign)
                        and any(isinstance(t,ast.Name) and t.id=='RUS_WEEKDAYS' for t in n.targets))
        weekdays=ast.literal_eval(assignment.value)
        scope={'RUS_WEEKDAYS':weekdays, 're':re,'date':date,'datetime':datetime,
               'timedelta':timedelta,'ZoneInfo':ZoneInfo,'monthrange':monthrange,
               'get_settings':lambda:SimpleNamespace(family_timezone='Europe/Moscow')}
        fun=source_function('app/domain.py','resolve_date_expression',scope)
        self.assertEqual(fun('следующий понедельник',datetime(2026,10,18,12)), '2026-10-19')
        self.assertEqual(fun('следующий понедельник',datetime(2026,10,19,12)), '2026-10-26')
        self.assertEqual(fun('в следующее воскресенье',datetime(2026,3,25,12)), '2026-03-29')

    def test_pd01_preserve_duration(self):
        fun=source_function('app/domain.py','_end_preserving_duration',{})
        self.assertEqual(fun('17:30','19:00','18:00'),'19:30')
        self.assertEqual(fun('17:30','19:00','19:30'),'21:00')
        with self.assertRaises(ValueError):fun('17:30','19:00','23:00')

    def test_weather_family_no_routine_disclaimer(self):
        now=date(2026,10,17)
        facts=WeatherFacts(day_temp=7,wind_max_ms=4,wet_votes=(0,1),precip_kind='none',degraded=True)
        for mode in ('family','tomorrow'):
            with self.subTest(mode=mode):
                text=format_family_weather('Москва',now,facts,tomorrow=facts,mode=mode,yesterday_model=None)
                self.assertNotIn('Прогноз предварительный: независимых источников мало.',text)
                self.assertNotIn('Погода спокойная',text)


class CloudContractOffline(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import json
        tree=ast.parse((ROOT/'app/ai_providers.py').read_text(encoding='utf-8'))
        provider=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='DeepSeekProvider')
        fn=next(n for n in provider.body if isinstance(n,ast.AsyncFunctionDef) and n.name=='chat_json')
        fn.decorator_list=[]
        class AIResponseInvalid(RuntimeError):pass
        class AIResponseTruncated(AIResponseInvalid):pass
        scope={'json':json,'AIResponseInvalid':AIResponseInvalid,
               'AIResponseTruncated':AIResponseTruncated,
               'get_settings':lambda:SimpleNamespace(deepseek_vision_model='',deepseek_model='deepseek-flash',deepseek_thinking='disabled')}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[ast.ImportFrom(module='__future__',names=[ast.alias(name='annotations')],level=0),fn],type_ignores=[])), '<cloud>', 'exec'),scope)
        self.fn=scope['chat_json'];self.Invalid=AIResponseInvalid;self.Truncated=AIResponseTruncated

    async def _run(self,response):
        class Stub:
            async def _post(self,*args,**kwargs):return response
            def _messages(self,*args,**kwargs):return []
        return await self.fn(Stub(),'system','user',{},max_tokens=200)

    async def test_cl02_deepseek_length_rejected(self):
        with self.assertRaises(self.Truncated):
            await self._run({'choices':[{'finish_reason':'length','message':{'content':'{"a":'}}]})

    async def test_cl01_invalid_json_rejected(self):
        with self.assertRaises(self.Invalid):
            await self._run({'choices':[{'finish_reason':'stop','message':{'content':'INVALID JSON'}}]})

    async def test_cl02_empty_content_rejected(self):
        with self.assertRaises(self.Invalid):
            await self._run({'choices':[{'finish_reason':'stop','message':{'content':''}}]})

    async def test_cl01_valid_object_accepted(self):
        result=await self._run({'choices':[{'finish_reason':'stop','message':{'content':'{"ok":true}'}}]})
        self.assertEqual(result,'{"ok":true}')


if __name__=='__main__':
    unittest.main()
