"""Independent audit findings C1-C5 and safety regression (no live secrets)."""
from __future__ import annotations

import ast
import asyncio
import logging
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile
import zipfile
import xml.etree.ElementTree as ET

from app.group_schedule import (
    group_calendar_bound_issues, grounded_records_from_slots,
    MAX_GROUP_SOURCE_CHARS, ai_record_key, ai_source_text, has_calendar_bounds, analyze_group_schedule,
    looks_like_multigroup, requested_owner, select_slots, analyze_group_schedule, verify_ai_records,
)
from app.models import BatchSourceType, ImportedRecord, BatchExtraction

SRC = '''Пятница:
Младшая группа 16:00-17:30 BMX
Средняя группа 17:30-19:00 BMX
Старшая группа 17:30-19:00 BMX
Суббота:
Младшая группа 9:00-10:30 BMX
Средняя группа 10:30-12:00 BMX+ОФП
Старшая группа 10:30-12:00 BMX+ОФП
Воскресенье Спортивный комплекс:
Все группы 10:00-12:00 BMX'''


class GroupAuditUnit(unittest.TestCase):
    def test_inflections(self):
        for phr in ('Тимур ходит в среднюю группу', 'о Тимуре, он в средней группе',
                    'Это Тимуру, средняя группа', 'Для Тимура: средняя группа'):
            who, group = requested_owner(phr, ['Тимур', 'Нина'])
            self.assertEqual(who, 'Тимур', phr)
            self.assertEqual(group, 'средняя', phr)

    def test_wrapped_bmx_not_replaced_by_ofp(self):
        src = 'Пятница:\nСредняя группа 17:30-19:00 BMX\nОФП'
        self.assertEqual(select_slots(src, 'средняя')[0].title, 'BMX+ОФП')

    def test_same_slot_in_specific_and_all_groups(self):
        src = 'Пятница:\nВсе группы 17:30-19:00 BMX\nСредняя группа 17:30-19:00 BMX+ОФП'
        slots = select_slots(src, 'средняя')
        self.assertEqual(len(slots), 1)
        self.assertEqual(slots[0].title, 'BMX+ОФП')
        self.assertTrue(verify_ai_records(slots, [SimpleNamespace(
            kind='recurring', weekday=4, weekdays=[], start_time='17:30:00', end_time='19:00')]))

    def test_invalid_ai_rows_fail_closed_without_typeerror(self):
        slots = select_slots(SRC, 'средняя')
        good = [SimpleNamespace(kind='recurring', weekday=s.weekday, weekdays=[],
                    start_time=s.start, end_time=s.end) for s in slots]
        for bad in (
            SimpleNamespace(kind='event', weekday=4, weekdays=[],start_time='17:30',end_time='19:00'),
            SimpleNamespace(kind='recurring', weekday=None, weekdays=[4, 5],start_time='17:30',end_time='19:00'),
            SimpleNamespace(kind='recurring', weekday=4, weekdays=[], start_time='no', end_time='19:00'),
        ):
            self.assertFalse(verify_ai_records(slots, [bad, *good[1:]]))
        self.assertFalse(verify_ai_records(slots, [good[0], good[0], *good[1:]]))

    def test_variants_and_selected_group_ai_text(self):
        s = 'Пт: Средняя группа 17-30-19-00 BMX\nСб: Средняя группа 10.30-12.00 BMX+ОФП'
        slots = select_slots(s, 'средняя')
        self.assertEqual([(x.weekday,x.start,x.end) for x in slots],
                         [(4,'17:30','19:00'),(5,'10:30','12:00')])
        self.assertIn('все группы', ai_source_text(select_slots(SRC, 'средняя')))

    def test_group_heading_on_separate_line(self):
        s = 'Пятница:\nМладшая группа\n16:00-17:30 BMX\nСредняя группа\n17:30-19:00 BMX'
        self.assertTrue(looks_like_multigroup(s))
        rows = select_slots(s, 'средняя')
        self.assertEqual([(x.weekday,x.start) for x in rows],[(4,'17:30')])

    def test_dated_and_seasonal_are_not_perpetual(self):
        self.assertTrue(has_calendar_bounds('Расписание с 15 октября по 15 мая'))
        self.assertTrue(has_calendar_bounds('17.10.2026'))
        self.assertFalse(has_calendar_bounds(SRC))

    def test_long_group_source_recognized_without_silent_truncation(self):
        large = SRC + ('\nЗаметка' * 9000) + SRC
        self.assertGreater(len(large), MAX_GROUP_SOURCE_CHARS)
        self.assertTrue(looks_like_multigroup(large))

    def test_wizard_uses_callback_user_id(self):
        # Verify the actual AST call in the document wizard is wired to `uid`
        tree = ast.parse((Path(__file__).resolve().parents[1]/'app/main.py').read_text(encoding='utf-8'))
        wizard = next(n for n in tree.body if isinstance(n,ast.AsyncFunctionDef)
                      and n.name == '_parse_import_wizard')
        calls = [n for n in ast.walk(wizard) if isinstance(n,ast.Call)
                 and isinstance(n.func,ast.Name) and n.func.id == '_handle_group_schedule']
        self.assertEqual(len(calls),1)
        kwargs = {x.arg:x.value for x in calls[0].keywords}
        self.assertIsInstance(kwargs['requester_user_id'], ast.Name)
        self.assertEqual(kwargs['requester_user_id'].id, 'uid')


class GroupAuditAsync(unittest.IsolatedAsyncioTestCase):
    async def test_bot_authored_wizard_message_scopes_draft_to_human(self):
        source=(Path(__file__).resolve().parents[1]/'app/main.py').read_text(encoding='utf-8')
        tree=ast.parse(source)
        func=next(n for n in tree.body if isinstance(n,ast.AsyncFunctionDef)
                  and n.name=='_handle_group_schedule')
        captured=[]
        async def people(): return ['Тимур','Нина']
        async def draft(chat,uid,content): captured.append((chat,uid,content))
        class M:
            from_user=SimpleNamespace(id=987654321)  # Telegram BOT id
            chat=SimpleNamespace(id=444)
            async def answer(self,*args,**kwargs): return None
        scope=dict(looks_like_multigroup=looks_like_multigroup,
                   looks_like_replace_multigroup=lambda source, hint='': False,
                   get_people=people, requested_owner=requested_owner,
                   MAX_GROUP_SOURCE_CHARS=MAX_GROUP_SOURCE_CHARS,
                   set_conversation_draft=draft,
                   BatchSourceType=BatchSourceType,
                   __name__='test')
        code=compile(ast.fix_missing_locations(ast.Module(body=[ast.ImportFrom(module='__future__',
                     names=[ast.alias(name='annotations')],level=0),func],type_ignores=[])),
                     '<main-handle>', 'exec')
        exec(code,scope)
        await scope['_handle_group_schedule'](M(),1,SRC,'', requester_user_id=123)
        self.assertEqual((captured[0][0],captured[0][1]),(444,123))
        self.assertEqual(captured[0][2]['source_text'],SRC)

    async def test_callback_user_is_used_in_ai_and_proposal(self):
        source=(Path(__file__).resolve().parents[1]/'app/main.py').read_text(encoding='utf-8')
        func=next(n for n in ast.parse(source).body if isinstance(n,ast.AsyncFunctionDef)
                  and n.name=='_complete_group_schedule')
        calls=[]
        class BotMessage:
            from_user=SimpleNamespace(id=987654321)
            chat=SimpleNamespace(id=444)
            async def answer(self, *args, **kwargs): pass
        slots=select_slots(SRC,'средняя')
        async def provider(): return 'deepseek'
        async def ai(*args, **kwargs):
            calls.append(('ai',kwargs['user_id']))
            return BatchExtraction(records=[ImportedRecord(kind='recurring',weekday=s.weekday,
                 start_time=s.start,end_time=s.end,title=s.title) for s in slots])
        async def build(*args,**kwargs):
            return SimpleNamespace(validation_status='SAFE',model_dump=lambda **kwargs:{'items':[]})
        async def propose(uid,*args):
            calls.append(('proposal',uid))
            return 42
        async def preview(*args,**kwargs): pass
        async def clear(*args): calls.append(('clear',args[1]))
        scope=dict(select_slots=select_slots,analyze_group_schedule=analyze_group_schedule,MAX_GROUP_SOURCE_CHARS=MAX_GROUP_SOURCE_CHARS,
                   has_calendar_bounds=has_calendar_bounds,get_runtime_provider_name=provider,
                   extract_records_from_source=ai,ai_source_text=ai_source_text,
                   verify_ai_records=verify_ai_records,ai_record_key=ai_record_key,
                   group_calendar_bound_issues=group_calendar_bound_issues,
                   grounded_records_from_slots=grounded_records_from_slots,
                   db_person_id=lambda person: asyncio.sleep(0, result=None),
                   settings=SimpleNamespace(batch_max_items=80),BatchSourceType=BatchSourceType,
                   build_batch_proposal=build,create_proposal=propose,
                   send_batch_preview=preview,clear_conversation_draft=clear,
                   log=logging.getLogger(__name__),__name__='test')
        code=compile(ast.fix_missing_locations(ast.Module(body=[ast.ImportFrom(module='__future__',
                  names=[ast.alias(name='annotations')],level=0),func],type_ignores=[])),
                  '<main-complete>', 'exec')
        exec(code,scope)
        await scope['_complete_group_schedule'](BotMessage(),1,SRC,'Тимур','средняя',
            requester_user_id=123)
        self.assertEqual(calls,[('proposal',123),('clear',123)])

    async def test_no_perpetual_events_from_dated_source(self):
        source=(Path(__file__).resolve().parents[1]/'app/main.py').read_text(encoding='utf-8')
        func=next(n for n in ast.parse(source).body if isinstance(n,ast.AsyncFunctionDef)
                  and n.name=='_complete_group_schedule')
        out=[]
        class M:
            from_user=SimpleNamespace(id=123)
            chat=SimpleNamespace(id=44)
            async def answer(self,text,*args,**kwargs): out.append(text)
        scope=dict(select_slots=select_slots,analyze_group_schedule=analyze_group_schedule,MAX_GROUP_SOURCE_CHARS=MAX_GROUP_SOURCE_CHARS,
                   has_calendar_bounds=has_calendar_bounds,group_calendar_bound_issues=group_calendar_bound_issues,
                   settings=SimpleNamespace(batch_max_items=80),
                   BatchSourceType=BatchSourceType, __name__='test')
        code=compile(ast.fix_missing_locations(ast.Module(body=[ast.ImportFrom(module='__future__',
                names=[ast.alias(name='annotations')],level=0),func],type_ignores=[])),
                '<main-complete>', 'exec')
        exec(code,scope)
        await scope['_complete_group_schedule'](M(),1,SRC+'\nРасписание на октябрь','Тимур','средняя')
        self.assertIn('сезонные',out[0])


class MediaAudit(unittest.TestCase):
    def test_txt_utf16_and_long_rejection(self):
        # No DB connection required: compile only the target function from media.
        source=(Path(__file__).resolve().parents[1]/'app/media.py').read_text(encoding='utf-8')
        fn=next(n for n in ast.parse(source).body if isinstance(n,ast.FunctionDef)
                and n.name=='extract_plain_text')
        scope=dict(get_settings=lambda:SimpleNamespace(max_upload_bytes=400000),
                   DocumentContent=lambda *a:a)
        code=compile(ast.fix_missing_locations(ast.Module(body=[fn],type_ignores=[])),
                     '<media-txt>', 'exec')
        exec(code,scope)
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'x.txt'
            p.write_bytes('Средняя группа 17:30-19:00 BMX'.encode('utf-16'))
            self.assertIn('Средняя группа',scope['extract_plain_text'](p)[1])
            p.write_text('q'*60001)
            with self.assertRaisesRegex(ValueError,'длиннее 60000'):
                scope['extract_plain_text'](p)

    def test_docx_table_cells_preserved_as_one_row(self):
        source=(Path(__file__).resolve().parents[1]/'app/media.py').read_text(encoding='utf-8')
        fn=next(n for n in ast.parse(source).body if isinstance(n,ast.FunctionDef)
                and n.name=='extract_docx_text')
        scope=dict(get_settings=lambda:SimpleNamespace(max_upload_bytes=400000),
                   DocumentContent=lambda *a:a,zipfile=__import__('zipfile'),
                   ET=__import__('xml.etree.ElementTree',fromlist=['ElementTree']),re=__import__('re'))
        code=compile(ast.fix_missing_locations(ast.Module(body=[fn],type_ignores=[])),
                     '<media-docx>', 'exec')
        exec(code,scope)
        # This fixture tests our stdlib DOCX reader; do not depend on
        # python-docx, which is intentionally absent from runtime requirements.
        namespace = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
        def tag(name):
            return '{' + namespace + '}' + name
        document = ET.Element(tag('document'))
        body = ET.SubElement(document, tag('body'))
        table = ET.SubElement(body, tag('tbl'))
        row = ET.SubElement(table, tag('tr'))
        for value in ('Пятница', 'Средняя группа', '17:30-19:00 BMX'):
            cell = ET.SubElement(row, tag('tc'))
            paragraph = ET.SubElement(cell, tag('p'))
            run = ET.SubElement(paragraph, tag('r'))
            ET.SubElement(run, tag('t')).text = value
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'x.docx'
            with ZipFile(p, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
                archive.writestr('word/document.xml', ET.tostring(
                    document, encoding='utf-8', xml_declaration=True))
            result=scope['extract_docx_text'](p)[1]
            self.assertIn('Пятница: Средняя группа | 17:30-19:00 BMX',result)
            self.assertEqual(len(select_slots(result,'средняя')),1)

if __name__=='__main__': unittest.main()
