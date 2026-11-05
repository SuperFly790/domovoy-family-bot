"""Prevent accidental enabling of experimental editor in controlled sideload."""
import ast
import unittest
from pathlib import Path

class ControlledReleaseTests(unittest.TestCase):
    def test_sideload_fails_closed_feature_gate(self):
        p = Path(__file__).resolve().parents[1] / 'scripts' / 'sideload_package.py'
        module = ast.parse(p.read_text(encoding='utf-8'))
        fn = next(n for n in module.body if isinstance(n, ast.FunctionDef) and n.name == 'install')
        assigns = [n for n in ast.walk(fn) if isinstance(n, ast.Assign) and any(
            isinstance(t, ast.Subscript) and isinstance(t.value, ast.Name) and t.value.id=='patch'
            and isinstance(t.slice, ast.Constant) and t.slice.value=='AI_EDIT_V0811_ENABLED' for t in n.targets)]
        self.assertEqual(len(assigns), 1)
        self.assertIsInstance(assigns[0].value, ast.Constant)
        self.assertEqual(assigns[0].value.value, 'false')

if __name__ == '__main__': unittest.main()
