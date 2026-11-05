from pathlib import Path
import sys
import unittest

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
suite = unittest.defaultTestLoader.discover(str(root / "tests"), pattern="test_*.py")
result = unittest.TextTestRunner(verbosity=2).run(suite)
print("HOMEWEATHER_OFFLINE_PASS" if result.wasSuccessful() else "HOMEWEATHER_OFFLINE_FAIL")
sys.exit(0 if result.wasSuccessful() else 1)
