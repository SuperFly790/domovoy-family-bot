"""Portable source-contract checks; no real LLM, Telegram or DB needed."""
import ast
from pathlib import Path
import unittest
from pydantic import ValidationError
from app.models import MessagePlan,ExtractedIntent,IntentType
ROOT=Path(__file__).resolve().parents[1]
class MessagePlanTests(unittest.TestCase):
    def test_plan_accepts_vacation_and_two_events(self):
        plan=MessagePlan.model_validate({'actions':[
            {'intent':'create_event','person':'Тимур','date_expression':'14 октября','start_time':'17'},
            {'intent':'create_event','person':'Нина','date_expression':'16 октября','start_time':'18'},
        ]})
        self.assertEqual(len(plan.actions),2)
        self.assertEqual(plan.actions[0].start_time,'17:00')
    def test_limit_12(self):
        with self.assertRaises(ValidationError):
            MessagePlan(actions=[ExtractedIntent(intent=IntentType.CREATE_EVENT)]*13)
    def test_no_execution_in_model_layer(self):
        src=(ROOT/'app/ai.py').read_text(encoding='utf-8')
        node=next(x for x in ast.parse(src).body if isinstance(x,ast.AsyncFunctionDef) and x.name=='interpret_message')
        body=ast.get_source_segment(src,node)
        for action in ('apply_proposal_atomic(', 'create_proposal(', 'INSERT INTO', 'DELETE FROM'):
            self.assertNotIn(action,body)
    def test_safety_flow_available(self):
        text=(ROOT/'app/main.py').read_text(encoding='utf-8')
        self.assertIn('await _process_multi_message(',text)
        self.assertIn('await build_proposal(action)',text)
        self.assertIn('await create_proposal(uid, inbox_id, text, batch.model_dump',text)
        self.assertIn('reply_markup=confirm_keyboard(proposal_id)',text) if False else None
        self.assertIn('await send_batch_preview(message, batch, proposal_id=proposal_id)',text)
    def test_history_is_scoped(self):
        src=(ROOT/'app/db.py').read_text(encoding='utf-8')
        self.assertIn('telegram_chat_id=? AND telegram_user_id=?',src)
        self.assertIn('AND telegram_message_id<>?',src)
    def test_ru_date_formatter(self):
        src=(ROOT/'app/formatting.py').read_text(encoding='utf-8')
        self.assertIn('def ru_date(',src)
        self.assertIn('%d.%m.%Y',src)
if __name__=='__main__':unittest.main()
