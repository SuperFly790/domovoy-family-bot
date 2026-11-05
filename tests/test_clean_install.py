import hashlib,json,os
from pathlib import Path
import tempfile,unittest
from unittest.mock import patch

class ResumeTests(unittest.TestCase):
    def test_interrupted_configured_install_resumes_without_reset(self):
        from deploy import clean_install as c
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)/'root';source=Path(td)/'source';root.mkdir();source.mkdir()
            (root/'clean-install.json').write_text(json.dumps({'product':c.MARKER}))
            (source/'VERSION').write_text('0.1.0\n')
            m={'files':{'VERSION':hashlib.sha256((source/'VERSION').read_bytes()).hexdigest()}}
            (source/'release-manifest.json').write_text(json.dumps(m))
            calls=[];fail=[True]
            class FakeEngine:
                def __init__(self,path):self.root=path;self.shared=path/'shared'
                def layout(self):(self.shared).mkdir(exist_ok=True)
                def recover(self):pass
                def active(self):return None
                def release(self,item):return self.root/'releases'/item['id']
                def python(self,item):return self.release(item)/'.venv/bin/python'
                def ops(self,item,command,interactive=False):
                    calls.append(command);(self.shared/'.env').write_text('SYNTHETIC_CONFIG')
                def trial(self,item):
                    if fail[0]:fail[0]=False;raise RuntimeError('injected after configure')
                def cutover(self,item):calls.append('cutover')
                def snapshot(self):return 'synthetic snapshot'
            def run(args,**kwargs):
                if '-m' in args and 'venv' in args:
                    dest=Path(args[-1]);(dest/'bin').mkdir(parents=True);(dest/'bin/python').write_text('fake')
            with patch.object(c,'ROOT',root),patch.object(c,'Engine',FakeEngine),patch.object(c,'verify_tree'),patch.object(c.subprocess,'run',side_effect=run):
                with self.assertRaisesRegex(RuntimeError,'injected'):c.install(source)
                c.install(source)
            self.assertEqual(calls,['configure','cutover'])
            self.assertEqual((root/'shared/.env').read_text(),'SYNTHETIC_CONFIG')
    def test_pid_liveness(self):
        from deploy.readiness import alive
        self.assertTrue(alive(os.getpid()));self.assertFalse(alive(-1));self.assertFalse(alive(None))
