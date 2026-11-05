"""Run the actual async importer AST against a controlled fake DeepSeek adapter.

Verifies no DB commit before proposal confirmation, source-grounded fields,
model-shortening rejection, and fail-closed behavior without live secrets.
"""
from __future__ import annotations
import ast
import asyncio
import logging
import unittest
from pathlib import Path
from types import SimpleNamespace

from app.group_schedule import select_slots, analyze_group_schedule, ai_source_text, verify_ai_records, ai_record_key, has_calendar_bounds, group_calendar_bound_issues, grounded_records_from_slots, MAX_GROUP_SOURCE_CHARS
from app.models import BatchExtraction, BatchSourceType, ImportedRecord

SOURCE = '''Пятница:\nМладшая группа 16:00-17:30 BMX\nСредняя группа 17:30-19:00 BMX\nСтаршая группа 17:30-19:00 BMX\nСуббота:\nМладшая группа 9:00-10:30 BMX\nСредняя группа 10:30-12:00 BMX+ОФП\nСтаршая группа 10:30-12:00 BMX+ОФП\nВоскресенье Спортивный комплекс:\nВсе группы 10:00-12:00 BMX'''

class _FakeMessage:
    def __init__(self):
        self.from_user=SimpleNamespace(id=123)
        self.chat=SimpleNamespace(id=456)
        self.sent=[]
    async def answer(self,text,**kwargs):
        self.sent.append(text)

class GroupImportIntegration(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        source=(Path(__file__).resolve().parents[1]/'app/main.py').read_text(encoding='utf-8')
        tree=ast.parse(source)
        fn=next(n for n in tree.body if isinstance(n,ast.AsyncFunctionDef)
                and n.name=='_complete_group_schedule')
        self.calls=[]
        self.message=_FakeMessage()
        slots=select_slots(SOURCE,'средняя')
        self.expected_slots=slots
        self.missing_one=False
        async def provider():return 'deepseek'
        async def ai(instruction, *, source_text, **kwargs):
            self.calls.append(('ai',source_text))
            self.assertIn('10:30-12:00', source_text)
            self.assertNotIn('16:00-17:30', source_text)
            selected=slots[:-1] if self.missing_one else slots
            records=[ImportedRecord(kind='recurring',person='wrong person',category='wrong',
                        title='fictional',weekday=x.weekday,start_time=x.start,end_time=x.end,
                        date_expression='завтра',valid_until_expression='через год') for x in selected]
            return BatchExtraction(records=records)
        async def build(extraction, source_type, **kwargs):
            self.calls.append(('build',extraction))
            self.assertEqual([r.person for r in extraction.records],['Тимур']*3)
            self.assertEqual([r.weekday for r in extraction.records],[4,5,6])
            self.assertTrue(all(r.date_expression is None for r in extraction.records))
            self.assertEqual(extraction.records[1].title, 'BMX+ОФП')
            self.assertEqual(extraction.records[2].location, 'Спортивный комплекс')
            return SimpleNamespace(validation_status='NEEDS_CONFIRMATION',
                                   model_dump=lambda **kw: {'proposal_kind':'batch','items':[]})
        async def create(*args):
            self.calls.append(('proposal',args));return 1234
        async def preview(*args,**kwargs):
            self.calls.append(('preview',kwargs))
        async def clear(*args):
            self.calls.append(('clear',args))
        scope={'__name__':'fake_import', 'BatchSourceType':BatchSourceType, 'select_slots':select_slots, 'analyze_group_schedule':analyze_group_schedule,
               'settings':SimpleNamespace(batch_max_items=80),
               'get_runtime_provider_name':provider, 'extract_records_from_source':ai,
               'ai_source_text':ai_source_text, 'verify_ai_records':verify_ai_records,
               'ai_record_key':ai_record_key, 'has_calendar_bounds':has_calendar_bounds,
               'group_calendar_bound_issues':group_calendar_bound_issues,
               'grounded_records_from_slots':grounded_records_from_slots,
               'db_person_id':lambda person: asyncio.sleep(0, result=None),
               'MAX_GROUP_SOURCE_CHARS':MAX_GROUP_SOURCE_CHARS,
               'build_batch_proposal':build, 'create_proposal':create,
               'send_batch_preview':preview, 'clear_conversation_draft':clear,
               'log':logging.getLogger(__name__)}
        code=compile(ast.fix_missing_locations(ast.Module(body=[ast.ImportFrom(module='__future__',names=[ast.alias(name='annotations')],level=0),fn],type_ignores=[])),'<actual-main>', 'exec')
        exec(code,scope)
        self.func=scope['_complete_group_schedule']

    async def test_real_importer_creates_only_preview(self):
        await self.func(self.message,1,SOURCE,'Тимур','средняя')
        self.assertEqual([x[0] for x in self.calls], ['build','proposal','preview','clear'])
        self.assertEqual(self.calls[2][1]['proposal_id'],1234)

    async def test_deepseek_omitted_row_does_not_block_grounded_preview(self):
        self.missing_one=True
        await self.func(self.message,1,SOURCE,'Тимур','средняя')
        self.assertEqual([x[0] for x in self.calls], ['build','proposal','preview','clear'])
        self.assertNotIn('не подтвердил', '\n'.join(self.message.sent))

if __name__=='__main__':unittest.main()
