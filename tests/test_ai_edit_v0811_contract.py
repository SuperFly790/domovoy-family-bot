"""Candidate-only integration tests. Uses a temporary SQLite DB and mocked DeepSeek.
No Telegram, network, installed bot or production database access.
"""
import asyncio
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from app import ai_edit_v0811 as edit
from app import agenda, db, domain
from app.migrations import SCHEMA_VERSION


class AIEditCandidateTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='domovoy-ai-edit-')
        self.addCleanup(self.temp.cleanup)
        settings = SimpleNamespace(database_path=str(Path(self.temp.name)/'test.db'),
                                   family_timezone='Europe/Moscow',
                                   legacy_holiday_suppression=False,
                                   cloud_ai_consent=False, deepseek_api_key='')
        self.patchers = [patch.object(mod, 'get_settings', return_value=settings)
                         for mod in (db, agenda, domain, edit)]
        for p in self.patchers:
            p.start(); self.addCleanup(p.stop)
        await db.init_db()
        async with db.connection() as conn:
            await conn.execute("INSERT INTO people(name,name_key,kind) VALUES('Нина','нина','child')")
            await conn.execute("INSERT INTO schedule_templates(person_id,category,category_key,title,weekday,week_parity,start_time,end_time,valid_from,valid_until,timezone) VALUES(1,'Танцы','dance','Танцы',1,'all','16:45','18:00','2026-01-01','2027-12-31','Europe/Moscow')")
            await conn.commit()
        base=datetime.now(ZoneInfo('Europe/Moscow')).date()
        self.target=base+timedelta(days=((1-base.weekday())%7 or 7))
        self.text=f'У Нины танцы {self.target.strftime("%d.%m.%Y")} во вторник в 17:00'
        self.parse=edit.EditParse(operation='EDIT_EXISTING',person_mention='Нина',
            activity_reference='танцы',target_date_expression=self.target.isoformat(),
            weekday=1,time_semantics='SET_START',new_start_time='17:00',new_end_time=None,
            edit_scope_hint='UNKNOWN', effective_from_expression=None,ambiguities=[],
            evidence_spans=['Нины','танцы','во вторник','17:00'])
        self.deepseek = patch.object(edit,'parse_request', new_callable=AsyncMock)
        mock=self.deepseek.start(); self.addCleanup(self.deepseek.stop)
        mock.return_value=self.parse
        self.assertEqual(SCHEMA_VERSION,4)

    async def _through_preview(self,scope='OCCURRENCE'):
        session,first=await edit.create_session(self.text, 1234,5678)
        self.assertEqual(session['stage'],'AWAIT_SCOPE')
        session,second=await edit.select_scope(session['id'],1234,5678,1,first,scope)
        body,display,third=await edit.meaning_confirm(session['id'],1234,5678,2,second)
        return session['id'],body,display,third

    async def test_occurrence_no_mutations_before_second_consent_and_idempotence(self):
        sid,body,display,nonce=await self._through_preview()
        self.assertIn('16:45–18:00 → 17:00–18:00',display)
        async with db.connection() as conn:
            n=(await (await conn.execute('SELECT count(*) FROM overrides')).fetchone())[0]
            self.assertEqual(n,0)
            n=(await (await conn.execute('SELECT count(*) FROM audit_log')).fetchone())[0]
            self.assertEqual(n,0)
        result=await edit.approve(sid,1234,5678,3,nonce)
        self.assertEqual((result['start'],result['end']),('17:00','18:00'))
        again=await edit.approve(sid,1234,5678,3,nonce)
        self.assertEqual(result,again)
        async with db.connection() as conn:
            rows=await (await conn.execute('SELECT * FROM overrides')).fetchall()
            self.assertEqual(len(rows),1)
            self.assertEqual(rows[0]['new_end_time'],'18:00')
            n=(await (await conn.execute('SELECT count(*) FROM audit_log WHERE edit_session_id=?',(sid,))).fetchone())[0]
            self.assertEqual(n,1)

    async def test_stale_preview_change_of_other_activity(self):
        sid,_,_,nonce=await self._through_preview()
        async with db.connection() as conn:
            await conn.execute("INSERT INTO events(person_id,category,category_key,title,event_date,start_time,end_time,timezone) VALUES(1,'BMX','bmx','BMX',?,'17:30','18:30','Europe/Moscow')",(self.target.isoformat(),))
            await conn.commit()
        with self.assertRaises(ValueError):
            await edit.approve(sid,1234,5678,3,nonce)
        async with db.connection() as conn:
            self.assertEqual((await (await conn.execute('SELECT count(*) FROM overrides')).fetchone())[0],0)
            self.assertEqual((await (await conn.execute('SELECT count(*) FROM audit_log')).fetchone())[0],0)

    async def test_wrong_user_and_nonce_refused(self):
        s,nonce=await edit.create_session(self.text,1234,5678)
        with self.assertRaises(PermissionError):
            await edit.select_scope(s['id'],1234,5679,1,nonce,'OCCURRENCE')
        with self.assertRaises(ValueError):
            await edit.select_scope(s['id'],1234,5678,1,'0'*12,'OCCURRENCE')

    async def test_start_equal_old_end_requires_clarification(self):
        edit.parse_request.return_value=self.parse.model_copy(update={'new_start_time':'18:00'})
        with self.assertRaises(ValueError):
            await edit.create_session(self.text.replace('17:00','18:00'),1234,5678)

    async def test_series_finite_split_without_rewriting_history(self):
        async with db.connection() as conn:
            await conn.execute('UPDATE schedule_templates SET valid_until=? WHERE id=1',
                               ((self.target+timedelta(days=30)).isoformat(),))
            await conn.commit()
        sid,body,display,nonce=await self._through_preview(scope='SERIES')
        self.assertEqual(body['affected_until'],(self.target+timedelta(days=30)).isoformat())
        result=await edit.approve(sid,1234,5678,3,nonce)
        self.assertEqual(result['scope'],'SERIES')
        async with db.connection() as conn:
            rows=await (await conn.execute('SELECT start_time,valid_from,valid_until FROM schedule_templates ORDER BY id')).fetchall()
            self.assertEqual(len(rows),2)
            self.assertEqual(rows[0]['valid_until'],(self.target-timedelta(days=1)).isoformat())
            self.assertEqual(rows[1]['valid_from'],self.target.isoformat())
            self.assertEqual(rows[1]['start_time'],'17:00')

    async def test_duty_no_new_session(self):
        edit.parse_request.return_value=self.parse.model_copy(update={'activity_reference':'дежурство'})
        with self.assertRaises(ValueError):
            await edit.create_session('У Нины дежурство во вторник в 17:00',1234,5678)


    async def test_deepseek_cannot_invent_different_date_same_weekday(self):
        # A wrong future Tuesday must not pass merely because weekday=1.
        fabricated=(self.target+timedelta(days=7)).isoformat()
        edit.parse_request.return_value=self.parse.model_copy(update={'target_date_expression':fabricated})
        with self.assertRaisesRegex(ValueError, 'Дата DeepSeek'):
            await edit.create_session(self.text,1234,5678)

    async def test_weekday_without_full_date_is_rejected(self):
        without_date='У Нины танцы во вторник в 17:00'
        edit.parse_request.return_value=self.parse.model_copy(update={'target_date_expression':self.target.isoformat()})
        with self.assertRaisesRegex(ValueError, 'полную дату'):
            await edit.create_session(without_date,1234,5678)

    async def test_multiple_different_dates_are_rejected(self):
        other=(self.target+timedelta(days=1)).strftime('%d.%m.%Y')
        with self.assertRaisesRegex(ValueError, 'одну полную дату'):
            await edit.create_session(self.text+' и '+other,1234,5678)

    async def test_ai_scope_hint_never_grants_series(self):
        edit.parse_request.return_value=self.parse.model_copy(update={'edit_scope_hint':'SERIES'})
        session,nonce=await edit.create_session(self.text,1234,5678)
        self.assertEqual(session['stage'],'AWAIT_SCOPE')
        self.assertEqual(session['meaning']['scope'],'UNKNOWN')

    async def test_replay_after_commit_requires_same_nonce(self):
        sid,_,_,nonce=await self._through_preview()
        await edit.approve(sid,1234,5678,3,nonce)
        with self.assertRaisesRegex(ValueError,'INVALID_COMMITTED_CALLBACK'):
            await edit.approve(sid,1234,5678,3,'0'*12)
        with self.assertRaises(PermissionError):
            await edit.approve(sid,1234,123456,3,nonce)

    async def test_stale_state_is_durable(self):
        sid,_,_,nonce=await self._through_preview()
        async with db.connection() as conn:
            await conn.execute("UPDATE schedule_templates SET title='Новые танцы' WHERE id=1")
            await conn.commit()
        with self.assertRaises(ValueError):
            await edit.approve(sid,1234,5678,3,nonce)
        async with db.connection() as conn:
            status=(await (await conn.execute('SELECT stage FROM ai_edit_sessions WHERE id=?',(sid,))).fetchone())[0]
            self.assertEqual(status,'STALE')

    async def test_new_overlap_is_rejected_before_preview(self):
        async with db.connection() as conn:
            await conn.execute("INSERT INTO events(person_id,category,category_key,title,event_date,start_time,end_time,timezone) VALUES(1,'BMX','bmx','BMX',?,'17:30','18:30','Europe/Moscow')",(self.target.isoformat(),))
            await conn.commit()
        session,first=await edit.create_session(self.text,1234,5678)
        session,second=await edit.select_scope(session['id'],1234,5678,1,first,'OCCURRENCE')
        with self.assertRaisesRegex(ValueError,'CONFLICT_OR_UNKNOWN_INTERVAL'):
            await edit.meaning_confirm(session['id'],1234,5678,2,second)
        async with db.connection() as conn:
            count=(await (await conn.execute('SELECT COUNT(*) FROM overrides')).fetchone())[0]
            self.assertEqual(count,0)

    async def test_series_with_future_override_is_blocked(self):
        async with db.connection() as conn:
            await conn.execute('UPDATE schedule_templates SET valid_until=? WHERE id=1',
                               ((self.target+timedelta(days=30)).isoformat(),))
            await conn.execute("INSERT INTO overrides(template_id,original_date,action,new_start_time,new_end_time) VALUES(1,?,'modify','16:00','17:00')",((self.target+timedelta(days=7)).isoformat(),))
            await conn.commit()
        session,nonce=await edit.create_session(self.text,1234,5678)
        with self.assertRaisesRegex(ValueError, 'исключения'):
            await edit.select_scope(session['id'],1234,5678,1,nonce,'SERIES')


if __name__=='__main__': unittest.main()
