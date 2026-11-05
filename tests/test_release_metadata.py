import ast
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]

class ReleaseMetadataTests(unittest.TestCase):
    def test_visible_version_consistent(self):
        version=(ROOT/'VERSION').read_text(encoding='utf-8').strip()
        module=ast.parse((ROOT/'app/__init__.py').read_text(encoding='utf-8'))
        value=next(n.value.value for n in module.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='__version__' for t in n.targets))
        self.assertEqual(value,version)

    def test_stt_explicit_disabled_not_overwritten(self):
        from scripts.sideload_package import stt_patch
        preserved=stt_patch(True,'STT_ENABLED=false\n',r'C:\stt\py.exe',r'C:\stt\model')
        # Existing operator STT settings (including disabled state) are not overwritten.
        self.assertEqual(preserved, {})
        self.assertEqual(stt_patch(True, 'STT_ENABLED=true\nSTT_PYTHON=myown.exe\n', 'new.exe', 'other-dir'), {})
        missing=stt_patch(True,'BOT_TOKEN=dummy\n','py','model')
        self.assertEqual(missing['STT_ENABLED'],'true')
        fresh=stt_patch(False,'','py','model')
        self.assertEqual(fresh['WEATHER_AUTO_SEND'],'false')
        self.assertEqual(fresh['STT_ENABLED'],'true')

    def test_version_verified_at_engine_boundary(self):
        code=(ROOT/'deploy/engine.py').read_text(encoding='utf-8')
        self.assertIn('APP_VERSION_MISMATCH',code)

    def test_worker_enforces_huggingface_offline(self):
        code=(ROOT/'app/voice_stt.py').read_text(encoding='utf-8')
        self.assertIn("HF_HUB_OFFLINE='1'",code)
