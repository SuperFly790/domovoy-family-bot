"""RC3 N1-N4 isolation tests. No network or production SQLite.

These tests intentionally run source-extracted handlers when aiogram/aiosqlite are
missing. They DO NOT replace real Dispatcher + aiosqlite Windows Gate 1.
"""
from __future__ import annotations

import asyncio
import re
import secrets
from datetime import date
from types import SimpleNamespace
import unittest

from tests.test_fix12_rc2_offline import source_function, DbFixture


def fake_markup(*, inline_keyboard):
    return SimpleNamespace(inline_keyboard=inline_keyboard)


def fake_button(*, text, callback_data):
    return SimpleNamespace(text=text, callback_data=callback_data)


class Chat:
    id = 51
    type = 'private'


class FakeMessage:
    chat = Chat()
    # Telegram callback.message.from_user is the BOT, not the actor.
    from_user = SimpleNamespace(id=999)
    def __init__(self):
        self.answers = []
    async def answer(self, text, **kwargs):
        self.answers.append((text, kwargs))
    async def edit_text(self, text, **kwargs):
        self.answers.append((text, kwargs))


class FakeCallback:
    def __init__(self, data, message=None):
        self.from_user = SimpleNamespace(id=10)
        self.message = message or FakeMessage()
        self.data = data
        self.acks = []
    async def answer(self, *args, **kwargs):
        self.acks.append((args, kwargs))


class TestN1DraftIsolation(unittest.IsolatedAsyncioTestCase):
    async def test_intent_draft_protected_on_main_add(self):
        state = {'kind':'intent', 'intent':{'intent':'CANCEL_EVENT'}, 'original_source_text':'Отмени BMX'}
        saved=[]
        async def read(*_):return state
        async def write(_chat,_uid,draft): saved.append((_chat,_uid,draft.copy()))
        scope={'get_conversation_draft':read,'set_conversation_draft':write,
               'draft_switch_keyboard':lambda token:'switch keyboard',
               'secrets':secrets}
        async def mint(*args):return saved[-1][2]['_action_token']
        scope['_draft_action_token']=mint
        handle=source_function('app/main.py','protect_draft_for_switch',scope)
        msg=FakeMessage()
        msg.from_user=SimpleNamespace(id=10)
        self.assertTrue(await handle(msg,'add'))
        self.assertEqual(saved[-1][1],10)
        self.assertEqual(saved[-1][2]['pending_switch_target'],'add')
        self.assertIn('незавершённый',msg.answers[-1][0])
        # _try_continue_draft stops here instead of refining old mutation.
        async def old_draft(*_):return saved[-1][2]
        did_refine=[]
        async def bogus(*_a,**_kw):did_refine.append(True)
        async def mint_current(*args):return saved[-1][2]['_action_token']
        step=source_function('app/main.py','_try_continue_draft',{
            'get_conversation_draft':old_draft,
            '_draft_action_token':mint_current,
            'draft_switch_keyboard':lambda token:'switch keyboard',
            'refine_draft':bogus,
        })
        self.assertTrue(await step(msg,'Добавь врачу на завтра в 15',17))
        self.assertEqual(did_refine,[])

    async def test_old_quickadd_keyboard_cannot_bypass_intent(self):
        state={'kind':'intent','intent':{'intent':'CANCEL_EVENT'}}
        async def read(*_):return state
        async def save(_ch,_user,copy):state.update(copy)
        scope={'get_conversation_draft':read,'set_conversation_draft':save,
               'draft_switch_keyboard':lambda token:'keyboard',
               'secrets':secrets}
        async def mint(*args):return state['_action_token']
        scope['_draft_action_token']=mint
        guard=source_function('app/main.py','protect_callback_draft_for_switch',scope)
        cb=FakeCallback('quickadd:event')
        self.assertTrue(await guard(cb,'add'))
        self.assertEqual(state['pending_switch_target'],'add')
        self.assertEqual(cb.from_user.id,10)
        self.assertNotEqual(cb.message.from_user.id,10)


    async def test_old_switch_button_cannot_discard_new_intent(self):
        state={'kind':'intent','_action_token':'b'*16,'pending_switch_target':'manual_edit'}
        cleared=[]
        async def get(*_):return state
        async def clear(*_):cleared.append(True)
        scope={'authorized':lambda uid:True,
               'settings':SimpleNamespace(allow_group_chats=False),
               'get_conversation_draft':get,'clear_conversation_draft':clear,
               'secrets':secrets}
        handler=source_function('app/main.py','draft_switch_callback',scope)
        stale=FakeCallback('draft:discard_and_switch:'+'a'*16)
        await handler(stale)
        self.assertEqual(cleared,[])
        self.assertEqual(state['kind'],'intent')
        self.assertTrue(stale.acks[-1][1].get('show_alert'))


class TestN2StaleClear(unittest.IsolatedAsyncioTestCase):
    async def test_stale_clear_rejected_and_manual_edit_cancelled(self):
        state={'kind':'manual_edit_input','session_id':99}
        cancelled=[]
        async def get(*_):return state
        async def save(_chat,_uid,draft):
            nonlocal state
            state=draft.copy()
        async def clear(*_):
            nonlocal state
            state=None
        async def set_status(sid,**kwargs):cancelled.append((sid,kwargs))
        async def cas(_chat,_uid,draft):
            nonlocal state
            if state != draft:return False
            state=None
            return True
        scope={'authorized':lambda uid:uid==10,
               'get_conversation_draft':get, 'set_conversation_draft':save,
               'clear_conversation_draft':clear,'clear_conversation_draft_if_current':cas,
               'set_manual_edit_status':set_status,
               'InlineKeyboardMarkup':fake_markup,
               'InlineKeyboardButton':fake_button,
               'secrets':secrets,'re':re}
        scope['_draft_action_token']=source_function('app/main.py','_draft_action_token',scope)
        scope['protect_callback_draft_for_switch']=lambda *a,**kw: False
        cb_fn=source_function('app/main.py','quick_add',scope)
        cb=FakeCallback('quickadd:clear')
        await cb_fn(cb)
        kb=cb.message.answers[-1][1]['reply_markup']
        stale_data=kb.inline_keyboard[0][0].callback_data
        self.assertIn('quickadd:clear:confirm:',stale_data)
        old_token=state['_action_token']
        state={'kind':'group_schedule','source_text':'Important NEW schedule','_action_token':secrets.token_hex(8)}
        # Deterministically ensure the synthetic new flow has a distinct token.
        while state['_action_token']==old_token:
            state['_action_token']=secrets.token_hex(8)
        await cb_fn(FakeCallback(stale_data))
        self.assertEqual(state['source_text'],'Important NEW schedule')
        self.assertEqual(cancelled,[])
        state={'kind':'manual_edit_input','session_id':99,'_action_token':old_token}
        await cb_fn(FakeCallback(stale_data))
        self.assertIsNone(state)
        self.assertEqual(cancelled[0][0],99)
        self.assertEqual(cancelled[0][1]['status'],'cancelled')

    async def test_unscoped_old_clear_confirm_rejected(self):
        state={'kind':'group_schedule','source_text':'new'}
        async def get(*_):return state
        scope={'authorized':lambda uid:True,'get_conversation_draft':get,
               'secrets':secrets}
        click=source_function('app/main.py','quick_add',scope)
        cb=FakeCallback('quickadd:clear:confirm')
        await click(cb)
        self.assertEqual(state['source_text'],'new')
        self.assertTrue(cb.acks[0][1].get('show_alert'))


class TestN3StalePeriod(unittest.IsolatedAsyncioTestCase):
    async def test_stale_cancel_cannot_cancel_new_wizard(self):
        token_old='a'*16
        token_new='b'*16
        state={'kind':'period_wizard','_action_token':token_new,'stage':'end'}
        async def get(*_):return state
        async def clear(*_):
            nonlocal state
            state=None
        async def cas(_chat,_uid,draft):
            nonlocal state
            if state != draft:return False
            state=None
            return True
        scope={'authorized':lambda uid:True,
               'settings':SimpleNamespace(allow_group_chats=False),
               'get_conversation_draft':get,'clear_conversation_draft':clear,
               'clear_conversation_draft_if_current':cas,'secrets':secrets}
        handler=source_function('app/main.py','period_callback',scope)
        old=FakeCallback('period:cancel:'+token_old)
        await handler(old)
        self.assertIsNotNone(state)
        self.assertTrue(old.acks[-1][1]['show_alert'])
        legacy=FakeCallback('period:cancel')
        await handler(legacy)
        self.assertIsNotNone(state)
        current=FakeCallback('period:cancel:'+token_new)
        await handler(current)
        self.assertIsNone(state)
        self.assertTrue(any('отменено' in answer[0] for answer in current.message.answers))


class TestN2N3AtomicCompareAndSwap(DbFixture, unittest.IsolatedAsyncioTestCase):
    async def test_old_button_cannot_clear_replaced_sqlite_draft(self):
        from datetime import datetime
        import json
        self.conn.execute(
            'INSERT INTO conversation_state(chat_id,user_id,draft_json) VALUES(?,?,?)',
            (51,10,json.dumps({'kind':'period_wizard','_action_token':'a'*16},ensure_ascii=False)),
        )
        self.conn.commit()
        scope={'connection':self.connection,'json':json}
        cas=source_function('app/db.py','clear_conversation_draft_if_current',scope)
        old={'kind':'period_wizard','_action_token':'a'*16}
        self.conn.execute('UPDATE conversation_state SET draft_json=? WHERE chat_id=51 AND user_id=10',
                          (json.dumps({'kind':'period_wizard','_action_token':'b'*16}),))
        self.conn.commit()
        self.assertFalse(await cas(51,10,old))
        current=self.conn.execute('SELECT draft_json FROM conversation_state').fetchone()[0]
        self.assertIn('bbbbbbbbbbbbbbbb',current)
        self.assertTrue(await cas(51,10,json.loads(current)))
        self.assertIsNone(self.conn.execute('SELECT draft_json FROM conversation_state').fetchone()[0])
        self.assertFalse(await cas(51,10,old))


class TestN3WizardButton(unittest.IsolatedAsyncioTestCase):
    async def test_period_wizard_keyboard_contains_fresh_token(self):
        saved=[]
        async def save(ch,uid,draft):saved.append(draft.copy())
        scope={'set_conversation_draft':save,'secrets':secrets,
               'InlineKeyboardMarkup':fake_markup,'InlineKeyboardButton':fake_button}
        begin=source_function('app/main.py','_begin_period_wizard',scope)
        msg=FakeMessage()
        await begin(msg,user_id=10,period_kind='vacation',persons=['Оля'])
        token=saved[-1]['_action_token']
        button=msg.answers[-1][1]['reply_markup'].inline_keyboard[0][0]
        self.assertEqual(button.callback_data, 'period:cancel:'+token)
        self.assertEqual(len(token),16)


class TestN4SQLiteSnapshot(DbFixture, unittest.IsolatedAsyncioTestCase):
    async def test_snapshot_reads_override_on_occurrence_date(self):
        self.conn.executescript('''CREATE TABLE schedule_templates (
            id INTEGER PRIMARY KEY,title TEXT,weekday INTEGER,start_time TEXT,
            end_time TEXT,updated_at TEXT,active INTEGER);
            CREATE TABLE overrides(template_id INTEGER,original_date TEXT,
            action TEXT,new_date TEXT,new_start_time TEXT,new_end_time TEXT,source TEXT);''')
        self.conn.execute("INSERT INTO schedule_templates VALUES(9,'BMX',4,'17:30','19:00','2026-10-17',1)")
        self.conn.execute("INSERT INTO overrides VALUES(9,'2026-10-23','modify',NULL,'16:00','17:00','manual')")
        self.conn.commit()
        scope={'connection':self.connection}
        snap=source_function('app/domain.py','_mutation_target_snapshot',scope)
        effective=source_function('app/domain.py','_effective_target_clocks',scope)
        item=await snap('template',9,'2026-10-23')
        self.assertEqual(effective(item),('16:00','17:00'))
        item_other=await snap('template',9,'2026-10-30')
        self.assertEqual(effective(item_other),('17:30','19:00'))


class TestN4EffectiveOverride(unittest.IsolatedAsyncioTestCase):
    async def test_effective_time_helper_modify_and_cleared(self):
        func=source_function('app/domain.py','_effective_target_clocks',{})
        base={'start_time':'17:30','end_time':'19:00'}
        self.assertEqual(func(base),('17:30','19:00'))
        self.assertEqual(func({**base,'override':{'action':'modify', 'new_start_time':'16:00','new_end_time':'17:00'}}),('16:00','17:00'))
        self.assertEqual(func({**base,'override':{'action':'modify', 'new_start_time':None,'new_end_time':'18:00'}}),('17:30','18:00'))
        self.assertEqual(func({**base,'override':{'action':'modify', 'new_start_time':'','new_end_time':None}}),(None,'19:00'))

    async def test_build_proposal_shifts_override_not_template(self):
        from app.models import ExtractedIntent, IntentType, ProposalPayload
        import re
        async def norm(*args,**kwargs):return ('bmx','BMX')
        async def pid(_):return 4
        async def target(*args):return ('template',9,'BMX',[])
        async def snap(*args,**kwargs):return {
            'id':9,'start_time':'17:30','end_time':'19:00',
            'override':{'action':'modify','new_start_time':'16:00','new_end_time':'17:00'}}
        scope={'re':re,'date':date,'normalize_category':norm,'person_id':pid,
               '_resolve_edit_target':target,'_mutation_target_snapshot':snap,
               'IntentType':IntentType,'ProposalPayload':ProposalPayload,
               'category_key_for_value':lambda x:'bmx',
               'resolve_date_expression':lambda x:x if x and x.startswith('2026-') else None,
               'validate_time':lambda x:True,
               '_assert_valid_interval':lambda s,e:None}
        for fn in ('relative_shift_minutes','_user_supplied_date_anchor','_explicit_weekdays_in_text',
                   '_effective_target_clocks','_shifted_clock','_end_preserving_duration','_source_explicit_new_end','_preserve_old_end_requested','build_proposal'):
            source_function('app/domain.py',fn,scope)
        given=ExtractedIntent(intent=IntentType.RESCHEDULE_EVENT,person='Тимур',title='BMX',
                              date_expression='2026-10-23',start_time='22:00',end_time='23:00')
        output=await scope['build_proposal'](given,source_text='Перенеси BMX Тимура в пятницу на полчаса позже')
        self.assertEqual(output.validation_status,'NEEDS_CONFIRMATION')
        self.assertEqual((output.intent.start_time,output.intent.end_time),('16:30','17:30'))
        # Preview must show the same effective 16:00–17:00 anchor.
        format_proposal = source_function('app/formatting.py', 'format_proposal', {
            'category_label_with_icon':lambda x:x, 'ru_date':lambda x:x,
            'WEEKDAYS_RU':{},
        })
        rendered = format_proposal(output)
        self.assertIn('БЫЛО: 16:00–17:00', rendered)
        self.assertIn('СТАНЕТ: 16:30–17:30', rendered)
        absolute=given.model_copy(update={'start_time':'18:00','end_time':None})
        output=await scope['build_proposal'](absolute,source_text='Перенеси BMX Тимура в пятницу на 18:00')
        self.assertEqual((output.intent.start_time,output.intent.end_time),('18:00','19:00'))
        async def cancelled(*args,**kw):return {
            'id':9,'start_time':'17:30','end_time':'19:00',
            'override':{'action':'cancel','new_start_time':None,'new_end_time':None}}
        scope['_mutation_target_snapshot']=cancelled
        output=await scope['build_proposal'](given,source_text='Перенеси BMX Тимура в пятницу на полчаса позже')
        self.assertEqual(output.validation_status,'AMBIGUOUS')


if __name__=='__main__':
    unittest.main()
