"""Windows setup contract tested on every host without real Win32 calls."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch, AsyncMock
from app import voice_stt
from deploy import process_job

class WindowsSetupTests(unittest.TestCase):
    def test_job_precedes_resume(self):
        child=object(); job=Mock(); order=[]
        proc=SimpleNamespace(_transport=SimpleNamespace(get_extra_info=lambda key: child))
        with patch.object(voice_stt.os,'name','nt'), patch.object(process_job,'ProcessJob',side_effect=lambda c: order.append(('assign',c)) or job), patch.object(process_job,'resume_suspended',side_effect=lambda c: order.append(('resume',c))):
            self.assertIs(voice_stt._prepare_worker(proc),job)
        self.assertEqual(order,[('assign',child),('resume',child)])
        job.close.assert_not_called()

    def test_resume_failure_closes_job(self):
        job=Mock();proc=SimpleNamespace(_transport=SimpleNamespace(get_extra_info=lambda key: object()))
        with patch.object(voice_stt.os,'name','nt'), patch.object(process_job,'ProcessJob',return_value=job), patch.object(process_job,'resume_suspended',side_effect=OSError('resume')):
            with self.assertRaises(OSError):voice_stt._prepare_worker(proc)
        job.close.assert_called_once()

    def test_missing_transport_fails_closed(self):
        with patch.object(voice_stt.os,'name','nt'), patch.object(process_job,'ProcessJob') as factory:
            with self.assertRaisesRegex(OSError,'TRANSPORT_UNAVAILABLE'):voice_stt._prepare_worker(object())
        factory.assert_not_called()

class SetupCleanupTests(unittest.IsolatedAsyncioTestCase):
    async def test_setup_failure_kills_and_reaps_child(self):
        proc=SimpleNamespace(returncode=None,kill=Mock(),communicate=AsyncMock(return_value=(b'',b'')))
        settings=SimpleNamespace(stt_enabled=True,stt_backend='local',stt_max_upload_mb=15,stt_max_duration_seconds=180,stt_model='small',stt_language='ru',stt_timeout_seconds=30,stt_python='',stt_model_dir='',database_path='test.db')
        with patch.object(voice_stt.asyncio,'create_subprocess_exec',AsyncMock(return_value=proc)), patch.object(voice_stt,'_prepare_worker',side_effect=AttributeError('private implementation unavailable')):
            with self.assertRaises(voice_stt.STTUnavailable) as cm:await voice_stt.transcribe_bytes(b'voice',settings)
        self.assertEqual(cm.exception.code,'STT_WORKER_UNAVAILABLE')
        proc.kill.assert_called_once();proc.communicate.assert_awaited_once()
