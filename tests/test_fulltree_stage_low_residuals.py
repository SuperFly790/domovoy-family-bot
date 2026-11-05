"""Source-stage regressions. No network, Telegram or real STT model."""
import io
import json
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from app import stt_worker

class WorkerBoundaryTests(unittest.TestCase):
    def _run(self, pieces):
        class Frame:
            sample_rate = samples = 16000
        class Container:
            streams = [SimpleNamespace(type='audio')]
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def decode(self, stream): yield Frame()
        class Model:
            def __init__(self, *a, **kw): pass
            def transcribe(self, audio, **kw):
                return iter(SimpleNamespace(text=s) for s in pieces), None
        stdout = io.StringIO()
        with patch.dict(sys.modules, {'av':SimpleNamespace(open=lambda raw:Container()),
                                     'faster_whisper':SimpleNamespace(WhisperModel=Model)}), \
             patch.object(sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(b'FAKE'))), \
             patch.object(sys, 'stdout', stdout):
            status=stt_worker.run(['--model','small','--language','ru','--model-dir','fixture',
                                   '--max-bytes','128','--max-seconds','180'])
        return status, json.loads(stdout.getvalue())

    def test_exactly_12000_single_segment_accepted(self):
        status, obj = self._run(['Я'*12000])
        self.assertEqual(status, 0)
        self.assertEqual(len(obj['text']), 12000)

    def test_exactly_12000_multi_segment_accepted(self):
        status, obj = self._run(['Я'*6000, 'Б'*5999])
        self.assertEqual(status, 0)
        self.assertEqual(len(obj['text']), 12000)

    def test_above_12000_rejected(self):
        status, obj = self._run(['Я'*6000, 'Б'*6000])
        self.assertEqual(status, 2)
        self.assertEqual(obj['error'], 'STT_TRANSCRIPT_TOO_LONG')

if __name__ == '__main__': unittest.main()
