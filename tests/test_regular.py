import os
import tempfile
import unittest
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.types import Message
from app import db, ops, regular
from app.config import get_settings


class RegularTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.dict(os.environ, DATABASE_PATH=tmp.name+"/calendar.db",
            ATTACHMENTS_DIR=tmp.name+"/files", BOT_TOKEN="123456:TEST_TOKEN",
            ADMIN_USER_ID="101", ALLOWED_USER_IDS="101,102"))
        get_settings.cache_clear()
        self.addCleanup(get_settings.cache_clear)
        await ops.initialize()
        self.a = await db.add_person("Тест Первый", "child")
        self.b = await db.add_person("Тест Второй", "child")
        self.c = await db.add_person("Тест Архив")
        self.moment = date(2026,12,24)
        self.enterContext(patch.object(regular,"today",return_value=self.moment))
        self.f = await self.insert(self.a, "Постоянное", weekday=3)
        self.u = await self.insert(self.a, "До даты", end="2027-01-20")
        await self.insert(self.a, "Прошлое", end="2026-12-23")
        await self.insert(self.a, "Будущее", start="2027-02-01")
        await self.insert(self.a, "Закрыто", active=0)
        await self.insert(self.b, "Другой", parity="even")
        await self.insert(self.c, "Архив")
        async with db.connection() as conn:
            await conn.execute("UPDATE people SET active=0 WHERE id=?", (self.c,))
            await conn.execute("INSERT INTO events(person_id,category,title,event_date,timezone) VALUES(?,'sport','Разовое',?,'Europe/Moscow')", (self.a,str(self.moment)))
            await conn.commit()

    async def insert(self, pid, title, *, weekday=0, start=None, end=None, active=1, parity="all"):
        async with db.connection() as conn:
            c=await conn.execute("""INSERT INTO schedule_templates(person_id,category,title,weekday,start_time,end_time,valid_from,valid_until,timezone,active,week_parity)
            VALUES(?,'sport',?,?,'14:00','15:00',?,?,'Europe/Moscow',?,?)""", (pid,title,weekday,start,end,active,parity))
            await conn.commit()
            return c.lastrowid

    async def test_scope_and_expiry(self):
        t,_ = await regular.panel(f"list:{self.a}:f:0")
        for label in ("Постоянное", "Будущее", "с 01.02.2027"):
            self.assertIn(label,t)
        for label in ("До даты", "Прошлое","Разовое","Архив","Другой","Закрыто"):
            self.assertNotIn(label,t)
        t,_ = await regular.panel("list:0:f:0")
        self.assertIn("Другой",t)
        self.assertIn("чётная неделя",t)
        self.assertNotIn("Архив",t)
        t,_ = await regular.panel(f"list:{self.a}:u:0")
        self.assertIn("До даты",t)
        self.assertNotIn("Прошлое",t)
        self.assertNotIn("Постоянное",t)
        self.assertIn("20.01.2027",t)

    async def test_boundary_and_bad_scope(self):
        await self.insert(self.a,"Окончание сегодня",end=str(self.moment))
        t,_ = await regular.panel(f"list:{self.a}:u:0")
        self.assertIn("Окончание сегодня",t)
        for cmd in (f"item:{self.b}:f:0:{self.f}",f"item:{self.a}:u:0:{self.f}"):
            t,kb=await regular.panel(cmd)
            self.assertIn("недоступна",t)
            self.assertFalse(any(b.callback_data.startswith("medit:") for row in kb.inline_keyboard for b in row))
        t,_=await regular.panel(f"list:{self.c}:f:0")
        self.assertIn("не активен",t)
        for cmd in ("list:0:f:-1","list:9999999999999999999:f:0","item:0:f:0:0","list:0:f:0:1","list:0:x:0"):
            t,_=await regular.panel(cmd)
            self.assertIn("устарела",t)

    async def test_pagination_limits(self):
        for i in range(25):
            await self.insert(self.a, "🔥"*400+str(i))
        _,r,count,page,pages=await regular.select_rows(self.a,"f",999999,self.moment)
        self.assertEqual(count,27)
        self.assertEqual(page,pages-1)
        self.assertLessEqual(len(r),regular.PAGE_SIZE)
        t,kb=await regular.panel(f"list:{self.a}:f:1")
        self.assertLess(len(t.encode("utf-16-le"))//2,4096)
        for row in kb.inline_keyboard:
            for b in row:
                self.assertLessEqual(len(b.callback_data.encode()),64)

    async def test_exact_moved_occurrence_and_location(self):
        moved=self.moment+timedelta(days=1)
        async with db.connection() as conn:
            await conn.execute("""INSERT INTO overrides(template_id,original_date,action,new_date,location_override)
                VALUES(?,?,'move',?,'Площадка тест')""",(self.f,str(self.moment),str(moved)))
            await conn.commit()
        t,kb=await regular.panel(f"item:{self.a}:f:0:{self.f}")
        self.assertIn("Место на эту дату: Площадка тест",t)
        expected=f"medit:i:{self.a}:{moved:%Y%m%d}:t:{self.f}:{self.moment:%Y%m%d}"
        self.assertTrue(any(b.callback_data==expected for row in kb.inline_keyboard for b in row))

    async def test_legacy_empty_until(self):
        await self.insert(self.a, "Старый шаблон", end="")
        t,_ = await regular.panel(f"list:{self.a}:f:0")
        self.assertIn("Старый шаблон", t)
        t,_ = await regular.panel(f"list:{self.a}:u:0")
        self.assertNotIn("Старый шаблон", t)

    async def test_past_move_opens_real_editor(self):
        from app import main
        prior=self.moment-timedelta(days=7)
        async with db.connection() as conn:
            await conn.execute("INSERT INTO overrides(template_id,original_date,action,new_date) VALUES(?,?,'move',?)",
                               (self.f,str(prior),str(self.moment)))
            await conn.execute("INSERT INTO overrides(template_id,original_date,action) VALUES(?,?,'cancel')",
                               (self.f,str(self.moment)))
            await conn.commit()
        _,kb=await regular.panel(f"item:{self.a}:f:0:{self.f}")
        data=next(b.callback_data for row in kb.inline_keyboard for b in row if b.callback_data.startswith("medit:"))
        self.assertEqual(data,f"medit:i:{self.a}:{self.moment:%Y%m%d}:t:{self.f}:{prior:%Y%m%d}")
        msg=MagicMock(spec=Message)
        msg.chat=SimpleNamespace(type="private",id=101)
        msg.edit_text=AsyncMock()
        cb=SimpleNamespace(message=msg,from_user=SimpleNamespace(id=101),data=data,answer=AsyncMock())
        with patch.object(main,"authorized",return_value=True):
            await main.manual_edit_callback(cb)
        self.assertIn("Ручная правка записи",msg.edit_text.await_args.args[0])
        async with db.connection() as conn:
            session=await (await conn.execute("SELECT target_id,target_date FROM manual_edit_sessions")).fetchone()
            self.assertEqual(tuple(session),(self.f,str(prior)))

    async def test_cancelled_and_readonly(self):
        async with db.connection() as conn:
            for week in range(4):
                await conn.execute("INSERT INTO overrides(template_id,original_date,action) VALUES(?,?,'cancel')",(self.f,str(self.moment+timedelta(weeks=week))))
            await conn.commit()
            before = [r async for r in conn.iterdump()]
        await regular.panel()
        await regular.panel("list:0:f:0")
        t,kb = await regular.panel(f"item:{self.a}:f:0:{self.f}")
        self.assertIn("нет доступного появления",t)
        self.assertFalse(any(b.callback_data.startswith("medit:") for row in kb.inline_keyboard for b in row))
        async with db.connection() as conn:
            self.assertEqual(before,[r async for r in conn.iterdump()])

    async def test_private_entry_and_callback(self):
        from app import main
        msg=MagicMock(spec=Message)
        msg.from_user=SimpleNamespace(id=101)
        msg.chat=SimpleNamespace(type="private",id=101)
        msg.answer=AsyncMock()
        msg.edit_text=AsyncMock()
        cb=SimpleNamespace(message=msg,from_user=SimpleNamespace(id=101),data="regular:open",answer=AsyncMock())
        with patch.object(main,"authorized",return_value=True), patch.object(main,"silent_deny",AsyncMock(return_value=False)), patch.object(regular,"panel",AsyncMock(return_value=("ok",None))) as panel:
            await main.regular_status(msg)
            msg.answer.assert_awaited_once()
            await main.regular_callback(cb)
            msg.edit_text.assert_awaited_once()
            msg.chat.type="group"
            await main.regular_status(msg)
            await main.regular_callback(cb)
            msg.chat.type="private"
            msg.chat.id=102
            await main.regular_callback(cb)
            self.assertEqual(panel.await_count,2)
        with patch.object(main,"authorized",return_value=False), patch.object(regular,"panel",AsyncMock()) as panel:
            msg.chat.id=101
            await main.regular_callback(cb)
            panel.assert_not_awaited()


if __name__=="__main__":
    unittest.main()
