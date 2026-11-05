import importlib.util
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from app.access_policy import admin_feature_allowed, shared_feature_allowed

class SecurityHardeningTests(unittest.TestCase):
    def test_admin_separate_from_family(self):
        cfg=SimpleNamespace(allowed_ids={101,102},admin_ids={101},family_equal_access=True)
        self.assertTrue(shared_feature_allowed(102,cfg))
        self.assertFalse(admin_feature_allowed(102,cfg))
        self.assertTrue(admin_feature_allowed(101,cfg))
        self.assertFalse(admin_feature_allowed(999,cfg))

    def test_release_rejects_secrets(self):
        spec=importlib.util.spec_from_file_location('packager',Path(__file__).resolve().parents[1]/'scripts'/'package_release.py')
        pkg=importlib.util.module_from_spec(spec);spec.loader.exec_module(pkg)
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);(root/'VERSION').write_text('0.8.7')
            self.assertEqual(len(pkg.files(root)),1)
            # This *specific* tracked template is safe and must remain packaged.
            (root/'.env.example').write_text('BOT_TOKEN=\n')
            self.assertIn(root/'.env.example', pkg.files(root))
            for rel in ['.env','family.db','shared/ssh/github_domovoy','backups/config.env','id_ed25519_foo','config.env.local','custom.env']:
                file=root/rel;file.parent.mkdir(parents=True,exist_ok=True);file.write_text('DUMMY')
                with self.assertRaisesRegex(RuntimeError,'RELEASE_SENSITIVE_FILE'):
                    pkg.files(root)
                file.unlink()

if __name__=='__main__': unittest.main()
