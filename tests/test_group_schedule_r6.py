"""R6 regression tests: dated dotted intervals, router parity, explicit replace.

These checks are offline and do NOT replace actual aiogram/DeepSeek/Windows tests.
"""
from __future__ import annotations

import ast
import unittest
from pathlib import Path
from types import SimpleNamespace

from app.group_schedule import (
    analyze_group_schedule,
    has_calendar_bounds,
    looks_like_multigroup,
    looks_like_unclassified_multigroup,
    looks_like_replace_multigroup,
)

ROOT = Path(__file__).resolve().parents[1]


class DottedDatesAndRoutingR6(unittest.TestCase):
    def test_two_calendar_dates_are_not_a_permanent_weekly_early_morning_event(self):
        for r in ('01.09-02.09', '01.09–02.09', '24.09-25.09',
                  '10.12 - 11.12', '01.09−02.09'):
            raw = f'Пт: Средняя группа {r} BMX'
            with self.subTest(r=r):
                self.assertTrue(has_calendar_bounds(raw), raw)
                result = analyze_group_schedule(raw, 'средняя')
                self.assertFalse(result.slots, result)
                self.assertTrue(result.unresolved, result)
                self.assertIn('диапазон дат', result.unresolved[0])

    def test_unambiguous_dot_clock_ranges_continue_to_work(self):
        for value in ('10.30-12.00','17.30-19.00','10.30–12.00'):
            raw = f'Пт: Средняя группа {value} BMX'
            with self.subTest(value=value):
                self.assertFalse(has_calendar_bounds(raw))
                r = analyze_group_schedule(raw, 'средняя')
                self.assertEqual(r.unresolved, [])
                self.assertEqual([(s.start, s.end) for s in r.slots],
                                 [('10:30','12:00')] if value.startswith('10.') else [('17:30','19:00')])

    def test_unicode_dashes_reach_bmx_group_router_not_generic(self):
        for dash in ('−','‑','‒','‐','–','—','~'):
            raw = (f'Пт: Младшая группа 16:00{dash}17:30 BMX\n'
                   f'Старшая группа 17:30{dash}19:00 BMX')
            with self.subTest(dash=repr(dash)):
                self.assertTrue(looks_like_multigroup(raw))
                self.assertFalse(looks_like_unclassified_multigroup(raw))

    def test_unclassified_unicode_dashes_stay_blocked_out_of_generic(self):
        src=('Расписание бассейна:\n'
             'Пт Младшая группа 17:00−18:00\n'
             'Средняя группа 18:00−19:00')
        self.assertTrue(looks_like_unclassified_multigroup(src))
        self.assertFalse(looks_like_multigroup(src))

    def test_year_range_routes_but_still_rejects_weekly_import(self):
        src=('Расписание BMX 2026-2027\n'
             'Пт: Младшая группа 2026-2027 BMX\n'
             'Средняя группа 2026-2027 BMX')
        self.assertTrue(looks_like_multigroup(src))
        result=analyze_group_schedule(src, 'средняя')
        self.assertTrue(has_calendar_bounds(result.calendar_source))

    def test_explicit_replace_is_detected_even_when_stop_token_hides_bmx_route(self):
        source=('Пт Младшая группа 16:00−17:30 BMX\n'
                'Средняя группа 17:30−19:00 BMX')
        self.assertTrue(looks_like_replace_multigroup(source,hint='Замени прошлое расписание Тимура'))
        self.assertFalse(looks_like_replace_multigroup(source,hint='Добавь расписание Тимура'))
        self.assertFalse(looks_like_replace_multigroup('Средняя группа 17:30-19:00 BMX',hint='замени'))

    def test_replace_request_never_turns_into_general_import(self):
        src=('Замени расписание BMX:\n'
             'Пт Младшая группа 16:00−17:30 BMX\n'
             'Средняя группа 17:30−19:00 BMX')
        self.assertTrue(looks_like_replace_multigroup(src,hint=src))
        self.assertFalse(looks_like_multigroup(src,hint=src))

    def test_wizard_no_unhandled_await_mode_change_status(self):
        main = (ROOT/'app/main.py').read_text(encoding='utf-8')
        self.assertNotIn("status='await_mode_change'", main)
        self.assertIn("meta.get('import_mode') == 'replace'", main)
        self.assertIn("status='expired'", main)
        self.assertIn('looks_like_replace_multigroup(group_source, hint=instruction)', main)
        self.assertIn('if looks_like_replace_multigroup(source, hint=instruction):', main)


class GroupHandlerReplaceR6(unittest.IsolatedAsyncioTestCase):
    async def test_text_message_replace_fails_before_any_draft_or_ai(self):
        source=(ROOT/'app/main.py').read_text(encoding='utf-8')
        tree=ast.parse(source)
        function=next(n for n in tree.body if isinstance(n,ast.AsyncFunctionDef)
                      and n.name=='_handle_group_schedule')
        async def should_not_be_called(*a,**kw):
            raise AssertionError('Draft/DB/AI unexpectedly called on replace')
        class Message:
            chat=SimpleNamespace(id=444)
            from_user=SimpleNamespace(id=123)
            def __init__(self): self.out=[]
            async def answer(self,txt,*a,**kw): self.out.append(txt)
        from app.group_schedule import MAX_GROUP_SOURCE_CHARS
        from app.models import BatchSourceType
        scope={'looks_like_replace_multigroup':looks_like_replace_multigroup,
               'looks_like_multigroup':looks_like_multigroup,
               'looks_like_unclassified_multigroup':looks_like_unclassified_multigroup,
               'get_people':should_not_be_called,
               'set_conversation_draft':should_not_be_called,
               'MAX_GROUP_SOURCE_CHARS':MAX_GROUP_SOURCE_CHARS,
               'BatchSourceType':BatchSourceType,
               '__name__':'test'}
        code=compile(ast.fix_missing_locations(ast.Module(body=[
            ast.ImportFrom(module='__future__',names=[ast.alias(name='annotations')],level=0),
            function],type_ignores=[])), '<test-r6>', 'exec')
        exec(code,scope)
        message=Message()
        src='Пт Младшая группа 16:00−17:30 BMX\nСредняя группа 17:30−19:00 BMX'
        handled=await scope['_handle_group_schedule'](message,1,src,'Замени расписание')
        self.assertTrue(handled)
        self.assertEqual(len(message.out),1)
        self.assertIn('Ничего не записано',message.out[0])
