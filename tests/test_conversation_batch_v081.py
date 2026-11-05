"""Execute real _process_multi_message from main AST using isolated controlled dependencies."""
from __future__ import annotations
import ast
import asyncio
import re
from pathlib import Path
from types import SimpleNamespace
import unittest
from app.models import MessagePlan,ExtractedIntent,IntentType,ProposalPayload,BatchSourceType,BatchProposalPayload
from app.duty_safety import is_duty_text, fold  # real source imports for AST-isolated functions
def _person_finder_from_source():
    source=(Path(__file__).resolve().parents[1]/'app/intent_router.py').read_text(encoding='utf-8')
    tree=ast.parse(source)
    funcs=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in {'_name_forms','_find_person','find_person_in_text'}]
    ns={'re':re, 'fold':fold}
    exec(compile(ast.fix_missing_locations(ast.Module(body=funcs,type_ignores=[])),'<real person finder>','exec'),ns)
    return ns['find_person_in_text']
find_person_in_text=_person_finder_from_source()

ROOT=Path(__file__).resolve().parents[1]

def get_real_batch_handler(namespace):
    src=(ROOT/'app/main.py').read_text(encoding='utf-8')
    fn=next(n for n in ast.parse(src).body if isinstance(n,ast.AsyncFunctionDef) and n.name=='_process_multi_message')
    exec(compile(ast.fix_missing_locations(ast.Module(body=[fn],type_ignores=[])),'<real batch handler>','exec'),namespace)
    return namespace['_process_multi_message']

class MultiBatchTests(unittest.TestCase):
    def make(self):
        state={'proposals':[],'previews':[],'drafts':[],'messages':[]}
        class Message:
            chat=SimpleNamespace(id=401)
            from_user=SimpleNamespace(id=101)
            async def answer(self,text,**kwargs):state['messages'].append(text)
        async def get_user(uid):return {'person_name':'Сергей'}
        async def build_proposal(intent):
            state['proposals'].append(intent)
            return ProposalPayload(intent=intent,validation_status='NEEDS_CONFIRMATION' if intent.person else 'AMBIGUOUS')
        async def create_proposal(*a,**kw):return 91
        async def clear_draft(*a,**kw):return None
        async def set_draft(chat,user,draft):state['drafts'].append(draft)
        async def show(message,batch,**kwargs):state['previews'].append((batch,kwargs))
        async def merge(intent,st):return intent
        from app.policy import gate_intent,ActionOrigin,GateDecision
        ns={'get_user':get_user,'build_proposal':build_proposal,'create_proposal':create_proposal,
            'clear_conversation_draft':clear_draft,'set_conversation_draft':set_draft,
            'send_batch_preview':show,'_merge_context':merge,'_explicit_context':lambda st:(st or {}).get('explicit_context') or {},
            'IntentType':IntentType,'BatchSourceType':BatchSourceType,'BatchProposalPayload':BatchProposalPayload,
            'find_person_in_text':find_person_in_text,'gate_intent':gate_intent,
            'ActionOrigin':ActionOrigin,'GateDecision':GateDecision,'is_duty_text':is_duty_text,'re':re}
        return get_real_batch_handler(ns),Message(),state
    def test_two_named_people_one_confirmation(self):
        fn,msg,out=self.make()
        plan=MessagePlan(actions=[ExtractedIntent(intent='create_event',person='Тимур',title='BMX',category='BMX',date_expression='14 октября'),
                                  ExtractedIntent(intent='create_event',person='Нина',title='Танцы',category='Танцы',date_expression='16 октября')])
        asyncio.run(fn(msg,1,'У Тимура BMX 14 октября, а у Нины танцы 16 октября',plan,{},['Тимур','Нина','Сергей']))
        self.assertEqual([x.person for x in out['proposals']],['Тимур','Нина'])
        self.assertEqual(len(out['previews']),1)
        self.assertEqual(out['previews'][0][1]['proposal_id'],91)
    def test_invented_people_rejected_to_clarification(self):
        fn,msg,out=self.make()
        plan=MessagePlan(actions=[ExtractedIntent(intent='create_event',person='Тимур',date_expression='14 октября'),
                                  ExtractedIntent(intent='create_event',person='Нина',date_expression='16 октября')])
        asyncio.run(fn(msg,1,'Запиши два события в октябре',plan,{},['Тимур','Нина','Сергей']))
        self.assertEqual([x.person for x in out['proposals']],[None,None])
        self.assertEqual(len(out['drafts']),1)
        self.assertNotIn('proposal_id',out['previews'][0][1])
    def test_mutating_destructive_batch_refused(self):
        fn,msg,out=self.make()
        plan=MessagePlan(actions=[ExtractedIntent(intent='create_event',title='BMX'),ExtractedIntent(intent='clear_schedule')])
        asyncio.run(fn(msg,1,'Создай и удали всё',plan,{},['Тимур','Нина']))
        self.assertFalse(out['proposals'])
        self.assertTrue(out['messages'])
    def test_self_pronoun_resolves_sender(self):
        fn,msg,out=self.make()
        plan=MessagePlan(actions=[ExtractedIntent(intent='create_event',title='Отпуск',category='Отпуск'),
                                  ExtractedIntent(intent='create_event',title='Поездка',category='Поездка')])
        asyncio.run(fn(msg,1,'У меня отпуск и поездка',plan,{},['Тимур','Нина','Сергей']))
        self.assertEqual([x.person for x in out['proposals']],['Сергей','Сергей'])
if __name__=='__main__':unittest.main()
