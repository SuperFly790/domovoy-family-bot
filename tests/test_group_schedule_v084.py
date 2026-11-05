"""v0.8.4 regression: group-specific, source-grounded DeepSeek pathway.

No live Telegram/DeepSeek required for these isolated, deterministic tests.
"""
from __future__ import annotations
import ast
import unittest
from pathlib import Path
from types import SimpleNamespace

from app.group_schedule import (looks_like_multigroup, requested_owner, select_slots,
                                ai_source_text, verify_ai_records)

SRC = '''Пятница:
Младшая группа 16:00-17:30 BMX
Средняя группа 17:30-19:00 BMX
Старшая группа 17:30-19:00 BMX

Суббота:
Младшая группа 9:00-10:30 BMX
Средняя группа 10:30-12:00
BMX+ОФП
Старшая группа 10:30-12:00 BMX+ОФП

Воскресенье Спортивный комплекс:
Все группы 10:00-12:00 BMX

Это расписание тренировок Тимура, он в средней группе.'''

class MultiGroupBMXTests(unittest.TestCase):
    def test_text_detects_multigroup_schedule(self):
        self.assertTrue(looks_like_multigroup(SRC))
        self.assertFalse(looks_like_multigroup('Тимур BMX в пятницу 17:30-19:00'))

    def test_owner_and_group_in_russian_inflection(self):
        self.assertEqual(requested_owner(SRC,['Тимур','Нина','Оля']), ('Тимур','средняя'))
        self.assertEqual(requested_owner('Тимур в средней группе', ['Тимур','Нина']), ('Тимур','средняя'))
        self.assertEqual(requested_owner('Нина в младшей группе', ['Тимур','Нина']), ('Нина','младшая'))
        self.assertEqual(requested_owner('не знаю, кто в какой группе', ['Тимур','Нина']), (None,None))

    def test_select_only_requested_group_and_all(self):
        slots=select_slots(SRC, 'средняя')
        self.assertEqual([(s.weekday,s.start,s.end) for s in slots],
            [(4,'17:30','19:00'),(5,'10:30','12:00'),(6,'10:00','12:00')])
        self.assertEqual(slots[1].title, 'BMX+ОФП')
        self.assertEqual(slots[2].location, 'Спортивный комплекс')
        self.assertNotIn('16:00', ai_source_text(slots))
        self.assertNotIn('09:00', ai_source_text(slots))

    def test_source_provenance_and_missing_ai_rows_fail_closed(self):
        slots=select_slots(SRC,'средняя')
        ai_rows=[SimpleNamespace(kind='recurring',weekday=s.weekday,weekdays=[],
                                 start_time=s.start,end_time=s.end) for s in slots]
        self.assertTrue(verify_ai_records(slots, ai_rows))
        self.assertFalse(verify_ai_records(slots, ai_rows[:-1]))
        self.assertFalse(verify_ai_records(slots, ai_rows + ai_rows[:1]))
        wrong=[*ai_rows[:-1], SimpleNamespace(kind='recurring', weekday=6,weekdays=[],
                start_time='09:00',end_time='10:30')]
        self.assertFalse(verify_ai_records(slots,wrong))

    def test_multiline_and_same_line_days(self):
        rows=select_slots('Пятница: Средняя группа 17:30-19:00 BMX\n'
                          'Суббота: Средняя группа 10:30-12:00 BMX+ОФП', 'средняя')
        self.assertEqual([x.weekday for x in rows],[4,5])

    def test_normal_weekly_planner_preserved(self):
        from app.weekly_schedule import reconstruct_weekly_schedule
        self.assertIsNotNone(reconstruct_weekly_schedule(
            'Английский Нина пн 15:40-16:20 пт 18:00-18:40', ['Нина','Тимур']))

    def test_main_has_ai_first_safe_ingress_and_document_routing(self):
        code=(Path(__file__).resolve().parents[1]/'app/main.py').read_text(encoding='utf-8')
        tree=ast.parse(code)
        names={n.name for n in tree.body if isinstance(n,ast.AsyncFunctionDef)}
        self.assertIn('_complete_group_schedule',names)
        self.assertIn('_handle_group_schedule',names)
        self.assertLess(code.index('if await _handle_group_schedule(message, inbox_id, text, text):'),
                        code.index('lost_intervals = missing_source_intervals(text, plan)'))
        self.assertIn('if auto_mode and await _handle_group_schedule(',code)
        self.assertIn("draft.get('kind') == 'group_schedule'",code)
        self.assertIn('grounded_records_from_slots(slots, person, group)',code)
        self.assertNotIn('verify_ai_records(slots, extracted.records)',code)
        self.assertIn("'.txt', '.docx'",code.replace('"','\''))

if __name__=='__main__':
    unittest.main()
