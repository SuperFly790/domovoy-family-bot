"""Role-parity tests that do not import aiogram or contact Telegram/API."""
from __future__ import annotations
import ast
import pathlib
import sys
import unittest
from types import SimpleNamespace

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.access_policy import family_member_allowed, shared_feature_allowed, admin_feature_allowed, proposal_action_allowed


class FamilyPermissionTests(unittest.TestCase):
    def setUp(self):
        self.parity = SimpleNamespace(allowed_ids={1001,1002,1003}, admin_user_id=1001,
                                      admin_ids={1001}, family_equal_access=True)
        self.legacy = SimpleNamespace(allowed_ids={1001,1002,1003}, admin_user_id=1001,
                                      admin_ids={1001}, family_equal_access=False)

    def test_admin_and_regular_have_same_shared_capabilities(self):
        for uid in (1001,1002,1003):
            self.assertTrue(family_member_allowed(uid,self.parity))
            self.assertTrue(shared_feature_allowed(uid,self.parity))
            self.assertTrue(proposal_action_allowed(uid,requester_id=1001,role='adult',settings=self.parity))

    def test_only_explicit_allowed_ids_can_access(self):
        for uid in (None,0,-1,999,False,'1002'):
            self.assertFalse(family_member_allowed(uid,self.parity))
            self.assertFalse(shared_feature_allowed(uid,self.parity))
            self.assertFalse(proposal_action_allowed(uid,requester_id=uid or 0,role='adult',settings=self.parity))

    def test_legacy_fallback_preserves_admin_role_controls(self):
        self.assertTrue(shared_feature_allowed(1001,self.legacy))
        self.assertFalse(shared_feature_allowed(1002,self.legacy))
        self.assertTrue(proposal_action_allowed(1001,1002,role='adult',settings=self.legacy))
        self.assertTrue(proposal_action_allowed(1002,1002,role='adult',settings=self.legacy))
        self.assertFalse(proposal_action_allowed(1002,1001,role='adult',settings=self.legacy))
        self.assertFalse(proposal_action_allowed(1003,1003,role='child',settings=self.legacy))

    def test_allowlisted_child_role_with_parity_enabled(self):
        # Deliberately explicit: in equality mode even DB role='child' is not a separate ACL.
        self.assertTrue(proposal_action_allowed(1003,1001,role='child',settings=self.parity))

    def test_admin_permission_calls_at_real_ai_provider_boundary(self):
        s=(ROOT/'app/ai_providers.py').read_text(encoding='utf-8')
        tree=ast.parse(s)
        for name in ('switch_runtime_provider','reset_runtime_provider'):
            fn=next(x for x in tree.body if isinstance(x,ast.AsyncFunctionDef) and x.name==name)
            calls=[c for c in ast.walk(fn) if isinstance(c,ast.Call) and isinstance(c.func,ast.Name)
                   and c.func.id == 'admin_feature_allowed']
            self.assertEqual(len(calls),1,name)
            self.assertTrue(any(isinstance(x,ast.Raise) and isinstance(x.exc,ast.Call)
                      and getattr(x.exc.func,'id',None)=='PermissionError' for x in ast.walk(fn)))

    def test_menu_recovery_and_identical_keyboard(self):
        main=(ROOT/'app/main.py').read_text(encoding='utf-8')
        ui=(ROOT/'app/notification_ui.py').read_text(encoding='utf-8')
        menu=(ROOT/'app/menu.py').read_text(encoding='utf-8')
        self.assertIn('from .menu import MAIN_KB',main)
        self.assertIn('from .menu import MAIN_KB',ui)
        for b in ('Семья','Добавить','Правка','Сегодня','Завтра','Неделя','Изменения','🌤 Погода','Настройки'):
            self.assertIn('text="'+b+'"',menu)
        self.assertIn('Command("menu")',main)
        self.assertIn('"главное меню"',main)
        self.assertIn('callback_data="nset:menu"',ui)
        self.assertIn('if action == "menu"',ui)
        self.assertIn('if await silent_deny(message):',main)

    def test_ex_admin_only_handlers_now_gate_via_allowlist(self):
        s=(ROOT/'app/main.py').read_text(encoding='utf-8')
        t=ast.parse(s)
        for name in ('person_add','usage_cmd','status'):
            fn=next(f for f in t.body if isinstance(f,ast.AsyncFunctionDef) and f.name==name)
            n=ast.get_source_segment(s,fn)
            self.assertIn('shared_feature_allowed(message.from_user.id, settings)',n,name)
            self.assertNotIn('message.from_user.id != settings.admin_user_id',n,name)
        proposal=next(f for f in t.body if isinstance(f,ast.AsyncFunctionDef) and f.name=='proposal_callback')
        self.assertIn('proposal_action_allowed(',ast.get_source_segment(s,proposal))

    def test_ai_settings_protected_at_callback_and_admin_provider_service(self):
        s=(ROOT/'app/notification_ui.py').read_text(encoding='utf-8')
        self.assertNotIn('uid not in settings.admin_ids',s)
        self.assertIn('admin_feature_allowed(uid, settings)',s)
        self.assertIn('переключение доступно только администратору',s)

    def test_config_defaults_to_equal_access_and_keeps_explicit_allowlist(self):
        s=(ROOT/'app/config.py').read_text(encoding='utf-8')
        self.assertIn('Field(default=False, alias="FAMILY_EQUAL_ACCESS")',s)
        self.assertIn('def allowed_ids(self)',s)


if __name__=='__main__':unittest.main()
