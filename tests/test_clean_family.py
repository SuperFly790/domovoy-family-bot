import asyncio
from datetime import date
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

class FamilyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        env=patch.dict(os.environ,{'BOT_TOKEN':'123456:TEST_TOKEN','ADMIN_USER_ID':'1001','ALLOWED_USER_IDS':'1001,1002','DATABASE_PATH':str(Path(self.tmp.name)/'family.db'),'ATTACHMENTS_DIR':str(Path(self.tmp.name)/'attachments'),'DOMOVOY_ENV_FILE':str(Path(self.tmp.name)/'absent'),'AI_PROVIDER':'off','DEFAULT_PEOPLE':'Тимур,Нина,Серёжа,Оля,Семья'})
        env.start();self.addCleanup(env.stop)
        from app.config import get_settings
        get_settings.cache_clear();self.addCleanup(get_settings.cache_clear)
        from app.ops import initialize
        await initialize()
    async def apply(self,action,**kw):
        from app.family import preview,confirm,select_once
        token,payload=await preview(1001,action,**kw)
        if action == 'event':
            await select_once(1001,token)
        await confirm(1001,token)
        return payload
    async def test_empty_on_boot_even_legacy_env(self):
        from app.family import people
        from app.ops import initialize
        await initialize();self.assertEqual(await people(True),[])
    async def test_ui_add_twenty_real_fsm_and_callbacks(self):
        from app.family_ui import callback,value,Form
        from app.family import people
        from aiogram.fsm.context import FSMContext
        from aiogram.fsm.storage.memory import MemoryStorage
        from aiogram.fsm.storage.base import StorageKey
        for count in (1,2,5,20):
            for i in range(len(await people()),count):
                uid=1001 if i%2 else 1002
                state=FSMContext(MemoryStorage(),StorageKey(bot_id=123456,chat_id=uid,user_id=uid))
                message=SimpleNamespace(answer=AsyncMock(),edit_text=AsyncMock(),from_user=SimpleNamespace(id=uid),text='Человек '+str(i))
                q=SimpleNamespace(data='fm:add',from_user=message.from_user,message=message,answer=AsyncMock())
                await callback(q,state);self.assertEqual(await state.get_state(),Form.value.state)
                await value(message,state);self.assertEqual(await state.get_state(),Form.kind.state)
                q.data='fm:kind:child';await callback(q,state)
                markup=message.answer.call_args.kwargs['reply_markup']
                q.data=markup.inline_keyboard[0][0].callback_data
                await callback(q,state)
            self.assertEqual(len(await people()),count)
    async def test_unicode_casefold_reserved_and_alias_conflicts(self):
        from app.family import preview,normalize_name,people
        for name in ('','  ','Семья','x\u200by','a\nb','<Имя>','123'):
            with self.assertRaises(ValueError):normalize_name(name)
        await self.apply('add',value='Алёна')
        with self.assertRaises(ValueError):await preview(1001,'add',value='АЛЁНА')
        await self.apply('add',value='Сергей');await self.apply('add',value='Серёжа')
        rows=await people();self.assertEqual(len(rows),3)
        with self.assertRaises(ValueError):await preview(1001,'alias',pid=rows[0]['id'],value='Серёжа')
    async def test_rename_archive_restore_id_and_history(self):
        from app.family import people
        from app.db import connection
        await self.apply('add',value='Нина',kind='adult');pid=(await people())[0]['id']
        async with connection() as db:
            await db.execute("INSERT INTO events(person_id,category,title,event_date,timezone) VALUES(?,'Врач','Приём','2026-10-11','Europe/Moscow')",(pid,));await db.commit()
        await self.apply('rename',pid=pid,value='Ниночка')
        await self.apply('archive',pid=pid);self.assertEqual(await people(),[])
        await self.apply('restore',pid=pid);self.assertEqual((await people())[0]['id'],pid)
        async with connection() as db:self.assertEqual((await (await db.execute('SELECT person_id FROM events')).fetchone())[0],pid)
    async def test_race_double_click_cancel_audit(self):
        from app.family import preview,confirm,people
        from app.db import connection
        token,_=await preview(1001,'add',value='Анна')
        results=await asyncio.gather(confirm(1001,token),confirm(1001,token),return_exceptions=True)
        self.assertEqual(sum(isinstance(r,ValueError) for r in results),1)
        other,_=await preview(1001,'add',value='Борис');await confirm(1001,other,True)
        self.assertEqual(len(await people()),1)
        async with connection() as db:self.assertEqual((await (await db.execute("SELECT COUNT(*) FROM audit_log WHERE action='family_add'")).fetchone())[0],1)
    async def test_owner_link_and_outsider_rejected(self):
        from app.family import preview,people
        await self.apply('add',value='Иван');pid=(await people())[0]['id']
        with self.assertRaises(PermissionError):await preview(1002,'link',pid=pid,value='1002')
        with self.assertRaises(PermissionError):await preview(9000,'add',value='Нельзя')
        await self.apply('link',pid=pid,value='1002')
        from app.db import get_user
        self.assertEqual((await get_user(1002))['person_id'],pid)
    async def test_common_event_no_person_and_one_agenda_row(self):
        from app.agenda import agenda_for_date
        from app.family import people
        await self.apply('event',value='2026-10-11|Поездка')
        self.assertEqual(await people(),[])
        for person in (None,'Анна','Борис'):
            items=await agenda_for_date(date(2026,10,11),person)
            self.assertEqual(len(items),1);self.assertEqual(items[0].person,'Семья')
        await self.apply('event_delete',value='1')
        self.assertEqual(await agenda_for_date(date(2026,10,11)),[])
    async def test_stale_revision_and_safe_reassignment(self):
        from app.family import preview,confirm,people
        await self.apply('add',value='Анна');await self.apply('add',value='Борис')
        a,b=await people()
        token,_=await preview(1001,'rename',pid=a['id'],value='Аня')
        await self.apply('kind',pid=a['id'],kind='adult')
        with self.assertRaises(ValueError):await confirm(1001,token)
        await self.apply('archive',pid=a['id'],target=b['id'])
    async def test_alias_explicit_lookup(self):
        from app.family import people
        from app.db import person_id
        await self.apply('add',value='Сергей');pid=(await people())[0]['id']
        self.assertIsNone(await person_id('Серёжа'))
        await self.apply('alias',pid=pid,value='Серёжа');self.assertEqual(await person_id('СЕРЁЖА'),pid)
    async def test_ambiguous_morphology_never_picks_first(self):
        from app.intent_router import find_person_in_text
        self.assertIsNone(find_person_in_text('Анна и Борис завтра',['Анна','Борис']))
        self.assertEqual(find_person_in_text('У Анны завтра',['Анна','Борис']),'Анна')
    async def test_middleware_prevents_outsider_and_groups_before_handler(self):
        from app.security import AllowlistMiddleware
        for uid,chat in ((9000,'private'),(1001,'group')):
            event=SimpleNamespace(from_user=SimpleNamespace(id=uid),chat=SimpleNamespace(type=chat))
            handler=AsyncMock();await AllowlistMiddleware()(handler,event,{})
            handler.assert_not_called()
    async def test_common_event_edit_preserves_id(self):
        from app.agenda import agenda_for_date
        await self.apply('event',value='2026-10-11|Поездка')
        await self.apply('event_edit',target=1,value='2026-10-12|Новая поездка')
        self.assertEqual(await agenda_for_date(date(2026,10,11)),[])
        item=(await agenda_for_date(date(2026,10,12)))[0]
        self.assertEqual(item.source_id,1);self.assertEqual(item.title,'Новая поездка')
    async def test_archive_preview_rejects_new_related_event(self):
        from app.family import preview,confirm,people
        from app.db import connection
        await self.apply('add',value='Нина');pid=(await people())[0]['id']
        token,_=await preview(1001,'archive',pid=pid)
        async with connection() as db:
            await db.execute("INSERT INTO events(person_id,category,title,event_date,timezone) VALUES(?,'Врач','Приём','2026-10-11','Europe/Moscow')",(pid,));await db.commit()
        with self.assertRaises(ValueError):await confirm(1001,token)
        self.assertEqual(len(await people()),1)
