"""Regression tests added after external v0.4 audits.

Offline, no aiogram, no live STT, no Windows, no external APIs.
Tests compile production function AST or exercise actual importable modules rather
than reimplementing the patched algorithm in the tests.
"""
from __future__ import annotations

import ast
import asyncio
import base64
from contextlib import asynccontextmanager
import io
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import voice_stt, stt_worker, homeweather


def extract(module: str, name: str, namespace: dict):
    tree = ast.parse((ROOT / 'app' / module).read_text('utf-8'))
    nodes = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name]
    assert len(nodes) == 1, name
    exec(compile(ast.fix_missing_locations(ast.Module(body=nodes, type_ignores=[])), '<actual ' + name + '>', 'exec'), namespace)
    return namespace[name]


class DB:
    def __init__(self, con): self.con = con
    async def execute(self, sql, args=()):
        return Cursor(self.con.execute(sql, args))


class Cursor:
    def __init__(self, cur): self.cur = cur
    async def fetchone(self): return self.cur.fetchone()
    async def fetchall(self): return self.cur.fetchall()


class PersonNotificationPrivacyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = sqlite3.connect(':memory:')
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
            CREATE TABLE people (id INTEGER PRIMARY KEY, name TEXT NOT NULL, active INTEGER);
            CREATE TABLE notification_person_preferences (user_id INTEGER, person_id INTEGER, enabled INTEGER);
            INSERT INTO people VALUES (1, 'Тимур', 1), (2, 'Оля', 1);
        ''')
        @asynccontextmanager
        async def connection():
            yield DB(self.db)
        self.namespace = {'connection': connection}
        self.people = extract('notifications.py', 'user_people_set', self.namespace)

    async def asyncTearDown(self): self.db.close()

    async def test_no_explicit_preferences_defaults_to_all(self):
        self.assertIsNone(await self.people(101))

    async def test_every_person_disabled_returns_empty_set(self):
        self.db.executemany('INSERT INTO notification_person_preferences VALUES (101,?,0)', [(1,), (2,)])
        self.assertEqual(await self.people(101), set())

    async def test_partial_filter_finds_only_enabled_active_people(self):
        self.db.executemany('INSERT INTO notification_person_preferences VALUES (101,?,?)', [(1,1), (2,0)])
        self.assertEqual(await self.people(101), {'тимур'})

    async def test_actual_filtered_agenda_rejects_all_when_disabled(self):
        self.db.executemany('INSERT INTO notification_person_preferences VALUES (101,?,0)', [(1,), (2,)])
        items = [SimpleNamespace(person='Тимур', category='Тренировка'), SimpleNamespace(person='Оля', category='Отпуск')]
        async def agenda_for_date(day): return items
        async def user_category_map(uid): return {'sports': {'digest_enabled': 1}}
        self.namespace.update(agenda_for_date=agenda_for_date, user_category_map=user_category_map,
                              category_key_for_value=lambda _: 'sports')
        agenda = extract('notifications.py', 'filtered_agenda_for_user', self.namespace)
        self.assertEqual(await agenda(101, None), [])
        self.db.execute('DELETE FROM notification_person_preferences')
        self.assertEqual(await agenda(101, None), items)

    def test_all_notification_callers_reject_explicit_empty_preferences(self):
        src = (ROOT / 'app/notifications.py').read_text('utf-8')
        tree = ast.parse(src)
        expected = ['filtered_agenda_for_user', 'build_user_digest', 'due_reminders_for_user',
                    'should_notify_change', 'due_period_notifications_for_user']
        for name in expected:
            node = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == name)
            guards = [ast.unparse(n.test) for n in ast.walk(node) if isinstance(n, ast.If)]
            self.assertTrue(any('people is not None' in g for g in guards), name)
            self.assertFalse(any(g.startswith('people and ') for g in guards), name)


class VisionMimeTests(unittest.TestCase):
    def setUp(self):
        self.ns = {'base64': base64, 'Any': object}
        mime = extract('ai_providers.py', '_image_mime', self.ns)
        tree = ast.parse((ROOT / 'app/ai_providers.py').read_text('utf-8'))
        provider = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'DeepSeekProvider')
        messages = next(n for n in provider.body if isinstance(n, ast.FunctionDef) and n.name == '_messages')
        exec(compile(ast.fix_missing_locations(ast.Module(body=[messages], type_ignores=[])), 'messages', 'exec'), self.ns)
        self.messages = self.ns['_messages']
        self.mime = mime

    def test_detects_and_sends_actual_png_jpeg_webp_gif_mime(self):
        fixtures = {
            'image/jpeg': b'\xff\xd8\xff\xe0a',
            'image/png': b'\x89PNG\r\n\x1a\na',
            'image/webp': b'RIFFxx00WEBPa',
            'image/gif': b'GIF89aa',
        }
        for mime, data in fixtures.items():
            with self.subTest(mime=mime):
                self.assertEqual(self.mime(data), mime)
                url = self.messages(None, 'system', 'user', [data])[1]['content'][1]['image_url']['url']
                self.assertTrue(url.startswith('data:' + mime + ';base64,'))
                self.assertEqual(base64.b64decode(url.split(',',1)[1]), data)

    def test_unsupported_bmp_is_not_mislabeled_as_jpeg(self):
        with self.assertRaises(ValueError): self.messages(None, 'x', 'y', [b'BM\x00\x00'])


class SpeechRegressionTests(unittest.IsolatedAsyncioTestCase):
    def _worker(self, text: str, model_factory=None):
        class Frame:
            sample_rate = samples = 16000
        class Container:
            streams = [SimpleNamespace(type='audio')]
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def decode(self, stream): yield Frame()
        class Model:
            def __init__(self,*a,**k):
                if model_factory: model_factory()
            def transcribe(self,audio,**kwargs):
                return iter([SimpleNamespace(text=text)]), None
        fake_av = SimpleNamespace(open=lambda raw: Container())
        output = io.StringIO()
        fake_stdin = SimpleNamespace(buffer=io.BytesIO(b'FAKEAUDIO'))
        with patch.dict(sys.modules, {'av':fake_av, 'faster_whisper':SimpleNamespace(WhisperModel=Model)}), \
             patch.object(sys,'stdin',fake_stdin), patch.object(sys,'stdout',output):
            return stt_worker.run(['--model','small','--language','ru','--model-dir','fake',
                                   '--max-bytes','1000','--max-seconds','180']), output.getvalue()

    def test_4500_character_transcript_is_valid(self):
        code, out = self._worker('д'*4500)
        self.assertEqual(code, 0)
        self.assertEqual(voice_stt.parse_result(out.encode()), 'д'*4500)

    def test_excessive_transcript_fails_with_distinct_code(self):
        code, out = self._worker('д'*12100)
        self.assertEqual(code, 2)
        self.assertIn('STT_TRANSCRIPT_TOO_LONG', out)
        with self.assertRaises(voice_stt.STTUnavailable) as cm:
            voice_stt.parse_result(out.encode())
        self.assertEqual(cm.exception.code, 'STT_TRANSCRIPT_TOO_LONG')

    def test_model_storage_error_is_sanitized(self):
        def storage_error(): raise PermissionError('sensitive model path')
        code, out = self._worker('ignored', model_factory=storage_error)
        self.assertEqual(code, 2)
        self.assertIn('STT_MODEL_STORAGE_ERROR', out)
        self.assertNotIn('sensitive model path', out)

    async def test_cancellation_terminates_and_reaps_child(self):
        begun = asyncio.Event()
        done = asyncio.Event()
        class Process:
            returncode = None
            killed = False
            async def communicate(self, _input=None):
                begun.set()
                await done.wait()
                return b'', b''
            def kill(self):
                self.killed = True
                self.returncode = -9
                done.set()
        process = Process()
        async def fake_create(*a,**k): return process
        settings = SimpleNamespace(stt_enabled=True,stt_backend='local',stt_max_upload_mb=15,
                                   stt_max_duration_seconds=180, stt_model='small',stt_language='ru',
                                   stt_timeout_seconds=30, stt_python='',stt_model_dir='', database_path='/tmp/test.db')
        with patch.object(voice_stt, '_prepare_worker', return_value=None), patch.object(voice_stt.asyncio,'create_subprocess_exec',fake_create):
            task = asyncio.create_task(voice_stt.transcribe_bytes(b'voice',settings))
            await asyncio.wait_for(begun.wait(), 1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError): await task
            self.assertTrue(process.killed)

    async def test_timeout_terminates_and_reaps_child(self):
        class Process:
            returncode = None
            killed = False
            calls = 0
            async def communicate(self, _input=None):
                self.calls += 1
                if self.calls == 1: raise asyncio.TimeoutError()
                return b'', b''
            def kill(self): self.returncode = -9; self.killed = True
        process = Process()
        async def fake_create(*a,**k): return process
        settings = SimpleNamespace(stt_enabled=True,stt_backend='local',stt_max_upload_mb=15,
                                   stt_max_duration_seconds=180, stt_model='small',stt_language='ru',
                                   stt_timeout_seconds=30, stt_python='',stt_model_dir='', database_path='/tmp/test.db')
        with patch.object(voice_stt, '_prepare_worker', return_value=None), patch.object(voice_stt.asyncio,'create_subprocess_exec',fake_create):
            with self.assertRaises(voice_stt.STTUnavailable) as cm:
                await voice_stt.transcribe_bytes(b'voice',settings)
        self.assertEqual(cm.exception.code,'STT_TIMEOUT')
        self.assertTrue(process.killed)
        self.assertEqual(process.calls,2)


class WeatherMapBoundsTests(unittest.TestCase):
    def test_old_failure_and_provider_backoff_entries_pruned(self):
        now = homeweather.clock.monotonic()
        original_backoff = dict(homeweather._provider_backoff)
        original_failure = dict(homeweather._cache_failure)
        try:
            homeweather._provider_backoff.update({('source',n):now-1 for n in range(160)})
            homeweather._cache_failure.update({('zone',n):now-1 for n in range(160)})
            homeweather._prune_backoff(now)
            homeweather._prune_weather_maps(('current',), now)
            self.assertFalse(any(v<=now for v in homeweather._provider_backoff.values()))
            self.assertFalse(any(v<=now for v in homeweather._cache_failure.values()))
        finally:
            homeweather._provider_backoff.clear(); homeweather._provider_backoff.update(original_backoff)
            homeweather._cache_failure.clear(); homeweather._cache_failure.update(original_failure)

class WeatherLockBoundsTests(unittest.TestCase):
    def test_no_eviction_of_captured_idle_locks(self):
        import asyncio
        old = dict(homeweather._cache_locks)
        try:
            homeweather._cache_locks.clear()
            for n in range(82): homeweather._cache_locks[('obsolete', n)] = asyncio.Lock()
            current = ('current', 83)
            lock = asyncio.Lock()
            homeweather._cache_locks[current] = lock
            homeweather._prune_weather_maps(current, homeweather.clock.monotonic())
            # An idle lock may already have a task about to acquire it.
            # Eviction could create two locks for the same key and race HTTP fetches.
            self.assertEqual(len(homeweather._cache_locks),83)
            self.assertIs(homeweather._cache_locks[current],lock)
        finally:
            homeweather._cache_locks.clear()
            homeweather._cache_locks.update(old)
