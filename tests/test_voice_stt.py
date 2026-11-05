"""Voice pipeline tests: stdlib/aiogram-free; never call Telegram, STT model, or network."""
from __future__ import annotations

import ast
import asyncio
import io
import json
import pathlib
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

ROOT=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from app import voice_stt


def settings(**kw):
    defaults=dict(stt_enabled=True, stt_backend='local', stt_python='', stt_model='small',
                  stt_language='ru', stt_timeout_seconds=40,
                  stt_max_upload_mb=15, stt_max_duration_seconds=180,
                  stt_model_dir='', database_path=str(ROOT/'fake_shared'/'family.db'))
    defaults.update(kw)
    return SimpleNamespace(**defaults)


class FakeProc:
    returncode=0
    def __init__(self,output):
        self.output=output
        self.killed=False
    async def communicate(self,data=None):
        self.input=data
        return self.output, b''
    def kill(self):
        self.killed=True
        self.returncode=-9


class VoiceTests(unittest.IsolatedAsyncioTestCase):
    def test_config_rejects_untrusted_models(self):
        for name in ('../../model','someuser/custom','bad'):
            with self.assertRaises(ValueError):voice_stt.validate_stt_config(settings(stt_model=name))
        voice_stt.validate_stt_config(settings())

    def test_disabled_not_forwarded(self):
        self.assertFalse(voice_stt.stt_enabled(settings(stt_enabled=False)))
        self.assertFalse(voice_stt.stt_enabled(settings(stt_backend='off')))

    def test_transcript_json_validates(self):
        self.assertEqual(voice_stt.parse_result(b'{"ok":true,"text":"test"}'),'test')
        for raw in (b'',b'null',b'{}',b'{"ok":true,"text":""}',b'{"ok":true,"text":44}',b'x'*30000):
            with self.subTest(raw=raw[:10]):
                with self.assertRaises(voice_stt.STTUnavailable):voice_stt.parse_result(raw)

    def test_missing_model_produces_bounded_error(self):
        with self.assertRaises(voice_stt.STTUnavailable) as cm:
            voice_stt.parse_result(b'{"ok":false,"error":"STT_MODEL_UNAVAILABLE"}')
        self.assertEqual(cm.exception.code,'STT_MODEL_UNAVAILABLE')
        with self.assertRaises(voice_stt.STTUnavailable) as cm:
            voice_stt.parse_result(b'{"ok":false,"error":"secret-path"}')
        self.assertEqual(cm.exception.code,'STT_RUNTIME_ERROR')

    async def test_subprocess_is_local_stdin_and_secret_free(self):
        seen={}
        proc=FakeProc(json.dumps({'ok':True,'text':'Завтра у Тимура тренировка'}).encode())
        async def fake_create(*args,**kwargs):
            seen['args']=args
            seen['kwargs']=kwargs
            return proc
        with patch.object(voice_stt, '_prepare_worker', return_value=None), patch.object(voice_stt.asyncio,'create_subprocess_exec',fake_create), \
             patch.dict(voice_stt.os.environ,{'BOT_TOKEN':'SECRET','DEEPSEEK_API_KEY':'DSSECRET','STT_SECRET':'NO'},clear=False):
            result=await voice_stt.transcribe_bytes(b'fake-local-ogg-bytes',settings())
        self.assertEqual(result,'Завтра у Тимура тренировка')
        self.assertEqual(proc.input,b'fake-local-ogg-bytes')
        self.assertEqual(seen['args'][1:3],('-m','app.stt_worker'))
        self.assertNotIn('BOT_TOKEN',seen['kwargs']['env'])
        self.assertNotIn('DEEPSEEK_API_KEY',seen['kwargs']['env'])
        self.assertNotIn('STT_SECRET',seen['kwargs']['env'])
        self.assertEqual(seen['kwargs']['stdin'],asyncio.subprocess.PIPE)

    async def test_file_size_guard_before_subprocess(self):
        with self.assertRaises(voice_stt.STTUnavailable) as cm:
            await voice_stt.transcribe_bytes(b'x'*1000,settings(stt_max_upload_mb=1,stt_enabled=False))
        self.assertEqual(cm.exception.code,'STT_DISABLED')
        with self.assertRaises(voice_stt.STTUnavailable) as cm:
            await voice_stt.transcribe_bytes(b'',settings())
        self.assertEqual(cm.exception.code,'STT_INVALID_INPUT')

    async def test_subprocess_timeout_kills_child(self):
        proc=FakeProc(b'')
        proc.returncode=None
        async def fake_create(*args,**kwargs):return proc
        original=voice_stt.asyncio.wait_for
        async def fake_wait(awaitable,timeout=None):
            awaitable.close() if hasattr(awaitable,'close') else None
            raise asyncio.TimeoutError()
        with patch.object(voice_stt, '_prepare_worker', return_value=None), patch.object(voice_stt.asyncio,'create_subprocess_exec',fake_create), \
             patch.object(voice_stt.asyncio,'wait_for',fake_wait):
            with self.assertRaises(voice_stt.STTUnavailable) as cm:
                await voice_stt.transcribe_bytes(b'abc',settings())
        self.assertTrue(proc.killed)
        self.assertEqual(cm.exception.code,'STT_TIMEOUT')

    def test_handlers_cover_audio_as_voice_and_document_before_catchall(self):
        main=(ROOT/'app/main.py').read_text(encoding='utf-8')
        tree=ast.parse(main)
        fn={x.name: x for x in tree.body if isinstance(x,ast.AsyncFunctionDef)}
        for name in ('voice_message','audio_message','document_message','_handle_audio_attachment','voice_status'):
            self.assertIn(name,fn)
        self.assertLess(main.index('@router.message(F.voice)'), main.index('@router.message(F.text)'))
        self.assertLess(main.index('@router.message(F.audio)'), main.index('@router.message(F.text)'))
        self.assertIn('if suffix in _AUDIO_EXTENSIONS',main)
        self.assertNotIn('await _handle_intent(message, recognized)',main)
        self.assertIn('Аудио и транскрипт автоматически в облако не отправляются',main)
        self.assertIn('await _try_handle_explicit_context(message, recognized)',main)
        self.assertIn('await silent_deny(message)',ast.get_source_segment(main,fn['_handle_audio_attachment']))
        self.assertIn('STT_ENABLED', (ROOT/'app/config.py').read_text(encoding='utf-8'))

    def test_stt_worker_duration_guard_and_decoder(self):
        from app import stt_worker
        class Frame:
            sample_rate=16000
            samples=16000
        class Container:
            streams=[SimpleNamespace(type='audio')]
            def __enter__(self):return self
            def __exit__(self,*args):return None
            def decode(self,stream):
                for _ in range(3):yield Frame()
        fake_av=SimpleNamespace(open=lambda _:Container())
        with patch.dict(sys.modules,{'av':fake_av}):
            with self.assertRaises(stt_worker.WorkerError) as cm:
                stt_worker._duration_checked_audio(b'audio',2)
            self.assertEqual(str(cm.exception),'STT_DURATION_EXCEEDED')
            self.assertIsInstance(stt_worker._duration_checked_audio(b'audio',3),io.BytesIO)

    def test_worker_success_with_fake_local_decoder(self):
        from app import stt_worker
        class Frame:
            sample_rate=16000
            samples=16000
        class Container:
            streams=[SimpleNamespace(type='audio')]
            def __enter__(self):return self
            def __exit__(self,*args):return None
            def decode(self,stream):yield Frame()
        class Model:
            def __init__(self,*args,**kwargs):
                self.kwargs=kwargs
                self.model=args[0]
            def transcribe(self,audio,**kwargs):
                assert audio.read()==b'FAKEAUDIO'
                return iter([SimpleNamespace(text=' В четверг у Тимура BMX ')]),None
        fake_av=SimpleNamespace(open=lambda _:Container())
        fake_whisper=SimpleNamespace(WhisperModel=Model)
        captured=io.StringIO()
        fake_stdin=SimpleNamespace(buffer=io.BytesIO(b'FAKEAUDIO'))
        with patch.dict(sys.modules,{'av':fake_av,'faster_whisper':fake_whisper}), \
             patch.object(sys,'stdin',fake_stdin), patch.object(sys,'stdout',captured):
            result=stt_worker.run(['--model','small','--language','ru','--model-dir','fake-model-cache',
                                   '--max-bytes','900','--max-seconds','180'])
        self.assertEqual(result,0)
        decoded=json.loads(captured.getvalue())
        self.assertTrue(decoded['ok'])
        self.assertEqual(decoded['text'],'В четверг у Тимура BMX')

    def test_worker_empty_audio_fails_closed(self):
        from app import stt_worker
        captured=io.StringIO()
        fake_stdin=SimpleNamespace(buffer=io.BytesIO(b''))
        with patch.object(sys,'stdin',fake_stdin), patch.object(sys,'stdout',captured):
            result=stt_worker.run(['--model','small','--language','ru','--model-dir','fake',
                                   '--max-bytes','900','--max-seconds','180'])
        self.assertEqual(result,2)
        self.assertEqual(json.loads(captured.getvalue())['error'],'STT_INVALID_INPUT')

    def test_no_raw_audio_or_secrets_stored_by_voice_module(self):
        src=(ROOT/'app/voice_stt.py').read_text(encoding='utf-8')
        self.assertIn('communicate(audio)',src)
        self.assertNotIn('open(audio',src)
        self.assertNotIn('requests.post',src)

if __name__=='__main__':unittest.main()
