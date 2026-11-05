"""RC4 targeted regression tests: source-level behavior plus real stdlib SQLite CAS.

Does NOT claim real aiogram.Dispatcher or aiosqlite integration. All tests
operate on isolated temporary data and never access the installed bot.
"""
from __future__ import annotations

import json
import re
import secrets
import unittest
from datetime import datetime, timezone, timedelta, date
from types import SimpleNamespace

from tests.test_fix12_rc2_offline import DbFixture, source_function
from tests.test_fix12_rc3_regressions import FakeMessage, FakeCallback, fake_button, fake_markup


class TestRC4DraftCancellation(DbFixture, unittest.IsolatedAsyncioTestCase):
    async def _prepare(self, draft):
        self.conn.execute('INSERT INTO conversation_state(chat_id,user_id,draft_json) VALUES(?,?,?)',
                          (51,10,json.dumps(draft,ensure_ascii=False)))
        self.conn.commit()
        scope={'connection':self.connection,'json':json,
               'get_settings':lambda:SimpleNamespace(draft_ttl_minutes=30),
               'datetime':datetime,'timezone':timezone,'timedelta':timedelta}
        getter=source_function('app/db.py','get_conversation_draft',scope)
        cleaner=source_function('app/db.py','clear_conversation_draft_if_current',scope)
        return getter,cleaner

    async def test_cancel_under_pending_switch_is_not_swallowed(self):
        for state in ('pending', 'suspended'):
            with self.subTest(state=state):
                draft={'kind':'intent','_action_token':'a'*16}
                draft['pending_switch_target']='manual_edit' if state=='pending' else None
                draft['suspended_by_view']=state=='suspended'
                if self.conn.execute('SELECT 1 FROM conversation_state WHERE chat_id=51').fetchone():
                    self.conn.execute('DELETE FROM conversation_state'); self.conn.commit()
                getter,cleaner=await self._prepare(draft)
                scope={'get_conversation_draft':getter,'clear_conversation_draft_if_current':cleaner}
                handler=source_function('app/main.py','_try_continue_draft',scope)
                msg=FakeMessage();msg.from_user=SimpleNamespace(id=10)
                self.assertTrue(await handler(msg,'отмена',100))
                self.assertIsNone(self.conn.execute('SELECT draft_json FROM conversation_state').fetchone()[0])
                self.assertIn('Черновик отменён',msg.answers[-1][0])

    async def test_manual_input_cancel_closes_correct_session(self):
        draft={'kind':'manual_edit_input','session_id':42,'pending_switch_target':'add'}
        getter,cleaner=await self._prepare(draft)
        closed=[]
        async def set_status(sid,**kw):closed.append((sid,kw));return True
        handler=source_function('app/main.py','_try_continue_draft',{
            'get_conversation_draft':getter,'clear_conversation_draft_if_current':cleaner,
            'set_manual_edit_status':set_status,
        })
        msg=FakeMessage();msg.from_user=SimpleNamespace(id=10)
        self.assertTrue(await handler(msg,'стоп',1))
        self.assertEqual(closed[0][0],42)
        self.assertEqual(closed[0][1]['status'],'cancelled')


class TestRC4DraftTokenCAS(DbFixture, unittest.IsolatedAsyncioTestCase):
    async def test_atomic_replace_rotates_and_rejects_stale_snapshot(self):
        scope={'connection':self.connection,'json':json,
               'datetime':datetime,'timezone':timezone,'timedelta':timedelta,
               'get_settings':lambda:SimpleNamespace(draft_ttl_minutes=30)}
        replace=source_function('app/db.py','replace_conversation_draft_if_current',scope)
        first={'kind':'intent','_action_token':'a'*16,'pending_switch_target':'add'}
        self.conn.execute('INSERT INTO conversation_state(chat_id,user_id,draft_json) VALUES(?,?,?)',
                          (51,10,json.dumps(first,ensure_ascii=False)))
        self.conn.commit()
        new={'kind':'intent','_action_token':'b'*16}
        self.assertTrue(await replace(51,10,first,new))
        self.assertFalse(await replace(51,10,first,{'kind':'intent'}))
        actual=json.loads(self.conn.execute('SELECT draft_json FROM conversation_state').fetchone()[0])
        self.assertEqual(actual['_action_token'],'b'*16)
        self.assertNotIn('pending_switch_target',actual)
        self.assertIn('_draft_expires_at',actual)

    async def test_weather_suspend_is_persisted_and_has_actions(self):
        state={'kind':'manual_edit_input','session_id':77,'_action_token':'a'*16}
        self.conn.execute('INSERT INTO conversation_state(chat_id,user_id,draft_json) VALUES(?,?,?)',
                          (51,10,json.dumps(state,ensure_ascii=False)))
        self.conn.commit()
        scope={'connection':self.connection,'json':json,
               'datetime':datetime,'timezone':timezone,'timedelta':timedelta,
               'get_settings':lambda:SimpleNamespace(draft_ttl_minutes=30)}
        getter=source_function('app/db.py','get_conversation_draft',scope)
        replace=source_function('app/db.py','replace_conversation_draft_if_current',scope)
        async def mint(_ch,_uid,draft):return draft['_action_token']
        scope={'get_conversation_draft':getter,'replace_conversation_draft_if_current':replace,
               '_draft_action_token':mint,'secrets':secrets,
               'draft_suspended_keyboard':lambda t:('resume',t)}
        suspend=source_function('app/main.py','_suspend_draft_for_readonly',scope)
        msg=FakeMessage();msg.from_user=SimpleNamespace(id=10)
        shown=await suspend(msg)
        current=json.loads(self.conn.execute('SELECT draft_json FROM conversation_state').fetchone()[0])
        self.assertTrue(current['suspended_by_view'])
        self.assertNotEqual(current['_action_token'],'a'*16)
        self.assertEqual(shown[1],('resume',current['_action_token']))
        self.assertEqual(current['kind'],'manual_edit_input')
        self.assertEqual(current['session_id'],77)


class TestRC4CallbackBehavior(unittest.IsolatedAsyncioTestCase):
    async def test_old_medit_close_does_not_erase_new_bmx_draft(self):
        cleared=[]
        async def clear(*_):cleared.append(True)
        handler=source_function('app/main.py','manual_edit_callback',{
            'authorized':lambda uid:True,'settings':SimpleNamespace(allow_group_chats=False),
            'clear_conversation_draft':clear,
            'datetime':datetime,'ZoneInfo':lambda _:timezone.utc,
            'settings':SimpleNamespace(allow_group_chats=False,family_timezone='Europe/Moscow',ai_edit_v0811_enabled=False),
        })
        cb=FakeCallback('medit:close')
        await handler(cb)
        self.assertEqual(cleared,[])
        self.assertIn('сохранены',cb.message.answers[-1][0])

    async def test_old_medit_action_is_guarded(self):
        called=[]
        async def guard(_cb,target):called.append(target);return True
        async def draft(*_):return {'kind':'group_schedule','source_text':'LOTS'}
        handler=source_function('app/main.py','manual_edit_callback',{
            'authorized':lambda uid:True,'settings':SimpleNamespace(allow_group_chats=False,family_timezone='Europe/Moscow',ai_edit_v0811_enabled=False),
            'datetime':datetime,'ZoneInfo':lambda x:timezone.utc,
            'get_conversation_draft':draft,'protect_callback_draft_for_switch':guard,
        })
        for data in ('medit:start','medit:p:2','medit:days:2:20261019',
                     'medit:d:2:20261019','medit:i:2:20261019:e:3',
                     'medit:a:3:cancel'):
            cb=FakeCallback(data)
            await handler(cb)
            self.assertEqual(called[-1],'manual_edit',data)

    async def test_period_photo_action_uses_protected_switch(self):
        protected=[]
        async def guard(_cb,target):protected.append(target);return True
        handler=source_function('app/main.py','holiday_menu_callback',{
            'authorized':lambda uid:True,'settings':SimpleNamespace(allow_group_chats=False),
            'protect_callback_draft_for_switch':guard,
            'vacation_menu_keyboard':lambda:None,'holiday_menu_keyboard':lambda:None,
        })
        await handler(FakeCallback('vacation:photo'))
        await handler(FakeCallback('holiday:add'))
        self.assertEqual(protected,['period_photo:vacation','period_add:school_holiday'])

    async def test_resume_rotates_token_and_disallows_replay(self):
        draft={'kind':'intent','pending_switch_target':'add','_action_token':'a'*16}
        async def getter(*_):return draft
        async def replace(_ch,_uid,old,new):
            nonlocal draft
            if draft != old:return False
            draft=new
            return True
        handler=source_function('app/main.py','draft_switch_callback',{
            'authorized':lambda uid:True,'settings':SimpleNamespace(allow_group_chats=False),
            'get_conversation_draft':getter,'replace_conversation_draft_if_current':replace,
            'secrets':secrets,
        })
        cb=FakeCallback('draft:resume:'+'a'*16)
        await handler(cb)
        self.assertNotIn('pending_switch_target',draft)
        self.assertNotEqual(draft['_action_token'],'a'*16)
        self.assertIn('Продолжайте уточнение',cb.message.answers[-1][0])
        stale=FakeCallback('draft:resume:'+'a'*16)
        await handler(stale)
        self.assertTrue(stale.acks[-1][1]['show_alert'])

    async def test_quick_clear_back_rotates_and_rejects_old_confirm(self):
        draft={'kind':'intent','_action_token':'b'*16}
        async def getter(*_):return draft
        async def replace(_ch,_uid,old,new):
            nonlocal draft
            if draft!=old:return False
            draft=new
            return True
        async def clear(*_):raise AssertionError('old confirm must not clear')
        handler=source_function('app/main.py','quick_add',{
            'authorized':lambda uid:True,'get_conversation_draft':getter,
            'replace_conversation_draft_if_current':replace,
            'clear_conversation_draft_if_current':clear,'secrets':secrets,
        })
        back=FakeCallback('quickadd:clear:back:'+'b'*16)
        await handler(back)
        self.assertNotEqual(draft['_action_token'],'b'*16)
        stale=FakeCallback('quickadd:clear:confirm:'+'b'*16)
        await handler(stale)
        self.assertTrue(stale.acks[-1][1]['show_alert'])


class TestRC4DomainContract(unittest.IsolatedAsyncioTestCase):
    def _setup_domain(self, snapshot):
        from app.models import ExtractedIntent, IntentType, ProposalPayload
        async def norm(*args,**kwargs):return ('bmx','BMX')
        async def pid(_):return 4
        async def target(*args):return ('template',9,'BMX',[])
        async def snap(*args,**kwargs):return snapshot
        scope={'re':re,'date':date,
               'normalize_category':norm,'person_id':pid,
               '_resolve_edit_target':target,'_mutation_target_snapshot':snap,
               'IntentType':IntentType,'ProposalPayload':ProposalPayload,
               'category_key_for_value':lambda x:'bmx',
               'resolve_date_expression':lambda x:x if x and x.startswith('2026-') else None,
               'validate_time':lambda x:True,
               '_assert_valid_interval':lambda s,e: (_ for _ in ()).throw(ValueError('Invalid end')) if s and e and s>=e else None}
        for func in ('relative_shift_minutes','_user_supplied_date_anchor','_explicit_weekdays_in_text',
                     '_effective_target_clocks','_shifted_clock','_end_preserving_duration',
                     '_source_explicit_new_end','_preserve_old_end_requested','build_proposal'):
            source_function('app/domain.py',func,scope)
        intent=ExtractedIntent(intent=IntentType.RESCHEDULE_EVENT,person='Тимур',title='BMX',
                               date_expression='2026-10-23',start_time='18:00',end_time=None)
        return scope['build_proposal'],intent

    async def test_explicitly_no_end_allows_new_start_without_invented_end(self):
        build,intent=self._setup_domain({'id':9,'start_time':'17:30','end_time':'19:00',
            'override':{'action':'modify','new_start_time':'16:40','new_end_time':''}})
        result=await build(intent,source_text='Перенеси BMX Тимура в пятницу на 18:00')
        self.assertEqual(result.validation_status,'NEEDS_CONFIRMATION')
        self.assertEqual(result.intent.start_time,'18:00')
        self.assertIsNone(result.intent.end_time)

    async def test_keep_old_end_explicit_instruction(self):
        build,intent=self._setup_domain({'id':9,'start_time':'17:30','end_time':'19:00','override':None})
        result=await build(intent,source_text='Перенеси BMX Тимура в пятницу на 18:00, но заканчиваем как обычно')
        self.assertEqual(result.validation_status,'NEEDS_CONFIRMATION')
        self.assertEqual(result.intent.end_time,'19:00')
        computed=await build(intent,source_text='Перенеси BMX Тимура в пятницу на 18:00')
        self.assertEqual(computed.intent.end_time,'19:30')

    async def test_llm_invented_end_is_ignored_for_only_start(self):
        build,intent=self._setup_domain({'id':9,'start_time':'17:30','end_time':'19:00',
            'override':{'action':'modify','new_start_time':'16:40','new_end_time':''}})
        intent=intent.model_copy(update={'end_time':'19:30'})  # invented by model
        result=await build(intent,source_text='Перенеси BMX Тимура в пятницу на 18:00')
        self.assertEqual(result.validation_status,'NEEDS_CONFIRMATION')
        self.assertIsNone(result.intent.end_time)

    async def test_llm_invented_end_does_not_override_user_keep_old_end(self):
        build,intent=self._setup_domain({'id':9,'start_time':'17:30','end_time':'19:00','override':None})
        intent=intent.model_copy(update={'end_time':'19:30'})
        result=await build(intent,source_text='Перенеси BMX Тимура в пятницу на 18:00, конец прежний')
        self.assertEqual(result.validation_status,'NEEDS_CONFIRMATION')
        self.assertEqual(result.intent.end_time,'19:00')

    async def test_preserve_end_invalid_interval_clarifies(self):
        build,intent=self._setup_domain({'id':9,'start_time':'17:30','end_time':'19:00','override':None})
        intent=intent.model_copy(update={'start_time':'20:00'})
        result=await build(intent,source_text='Перенеси BMX Тимура в пятницу на 20:00, конец прежний')
        self.assertEqual(result.validation_status,'AMBIGUOUS')

    async def test_unknown_end_without_explicit_override_does_not_guess(self):
        build,intent=self._setup_domain({'id':9,'start_time':'17:30','end_time':None,'override':None})
        result=await build(intent,source_text='Перенеси BMX Тимура в пятницу на 18:00')
        self.assertEqual(result.validation_status,'AMBIGUOUS')


if __name__=='__main__':
    unittest.main()
