"""Local speech-to-text subprocess integration; stdlib-only in the Telegram process.

Privacy: bytes go to a local child via stdin. No audio is written to disk by
this module, and errors never include transcripts, audio, or env secrets.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import sys
from pathlib import Path

_ALLOWED_MODELS = frozenset({'tiny','base','small','medium','large-v2','large-v3','large-v3-turbo'})
_ALLOWED_LANGUAGES = frozenset({'ru','en','auto'})
_ALLOWED_BACKENDS = frozenset({'local','off'})
_MAX_TRANSCRIPT_CHARS = 12_000
_MAX_OUTPUT_BYTES = 65_536
_SINGLE_FLIGHT = asyncio.Semaphore(1)
_log = logging.getLogger(__name__)


class STTUnavailable(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def stt_enabled(s) -> bool:
    return bool(s.stt_enabled and s.stt_backend == 'local')


def validate_stt_config(s) -> None:
    if s.stt_backend not in _ALLOWED_BACKENDS:
        raise ValueError('Invalid STT_BACKEND')
    if s.stt_model not in _ALLOWED_MODELS:
        raise ValueError('Unsupported STT_MODEL (no arbitrary model identifiers)')
    if s.stt_language not in _ALLOWED_LANGUAGES:
        raise ValueError('Invalid STT_LANGUAGE')
    if not 5 <= s.stt_max_duration_seconds <= 600:
        raise ValueError('Invalid STT_MAX_DURATION_SECONDS')
    if not 1 <= s.stt_max_upload_mb <= 20:
        raise ValueError('Invalid STT_MAX_UPLOAD_MB')
    if not 15 <= s.stt_timeout_seconds <= 600:
        raise ValueError('Invalid STT_TIMEOUT_SECONDS')


def limits(s) -> tuple[int, int]:
    return int(s.stt_max_upload_mb) * 1024 * 1024, int(s.stt_max_duration_seconds)


def _python_path(s) -> str:
    return str(s.stt_python).strip() or sys.executable


def _model_dir(s) -> str:
    raw = str(s.stt_model_dir).strip()
    if raw:
        return str(Path(raw).resolve())
    return str((Path(s.database_path).resolve().parent / 'stt_models').resolve())


def parse_result(payload: bytes) -> str:
    if not payload or len(payload) > _MAX_OUTPUT_BYTES:
        raise STTUnavailable('STT_BAD_OUTPUT')
    try:
        result = json.loads(payload.decode('utf-8'))
    except (UnicodeError, ValueError) as exc:
        raise STTUnavailable('STT_BAD_OUTPUT') from exc
    if not isinstance(result, dict):
        raise STTUnavailable('STT_BAD_OUTPUT')
    if result.get('ok') is not True:
        error = result.get('error')
        allowed = {'STT_DEPENDENCY_MISSING','STT_MODEL_UNAVAILABLE','STT_DECODE_FAILED',
                   'STT_DURATION_EXCEEDED','STT_EMPTY_SPEECH','STT_INVALID_INPUT','STT_RUNTIME_ERROR',
                   'STT_TRANSCRIPT_TOO_LONG','STT_MODEL_STORAGE_ERROR'}
        raise STTUnavailable(error if error in allowed else 'STT_RUNTIME_ERROR')
    text = result.get('text')
    if not isinstance(text, str) or not text.strip() or len(text) > _MAX_TRANSCRIPT_CHARS:
        raise STTUnavailable('STT_TRANSCRIPT_TOO_LONG' if isinstance(text, str) and len(text) > _MAX_TRANSCRIPT_CHARS else 'STT_EMPTY_SPEECH')
    return text.strip()


async def _stop_worker(proc) -> None:
    """Best-effort bounded termination; never leave a timed-out child running."""
    if proc is None:
        return
    if proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass  # Child already exited.
        except OSError:
            _log.warning('STT_CHILD_KILL_FAILED')
    # Reap even if process exited between the check and kill.
    try:
        await asyncio.wait_for(proc.communicate(), timeout=5)
    except asyncio.TimeoutError:
        _log.warning('STT_CHILD_REAP_TIMEOUT')
    except (OSError, ProcessLookupError):
        _log.warning('STT_CHILD_REAP_FAILED')


def _prepare_worker(proc):
    """Assign a suspended Windows child to a job before allowing it to run."""
    if os.name != 'nt':
        return None
    from deploy.process_job import ProcessJob, resume_suspended
    transport = getattr(proc, '_transport', None)
    child = transport.get_extra_info('subprocess') if transport is not None else None
    if child is None:
        raise OSError('STT_PROCESS_TRANSPORT_UNAVAILABLE')
    job = ProcessJob(child)
    try:
        resume_suspended(child)
    except BaseException:
        job.close()
        raise
    return job


async def transcribe_bytes(audio: bytes, settings) -> str:
    """Raises STTUnavailable. Does not expose env/token values or audio in logs."""
    if not stt_enabled(settings):
        raise STTUnavailable('STT_DISABLED')
    max_bytes, max_seconds = limits(settings)
    if not audio or len(audio) > max_bytes:
        raise STTUnavailable('STT_INVALID_INPUT')
    cmd = [_python_path(settings), '-m', 'app.stt_worker',
           '--model', settings.stt_model, '--language', settings.stt_language,
           '--model-dir', _model_dir(settings), '--max-seconds', str(max_seconds),
           '--max-bytes', str(max_bytes)]
    # Run the worker with a known module root regardless of bot's working dir.
    cwd = str(Path(__file__).resolve().parent.parent)
    if _SINGLE_FLIGHT.locked():
        raise STTUnavailable('STT_BUSY')
    async with _SINGLE_FLIGHT:
        proc = None
        job = None
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                cwd=cwd,
                creationflags=0x08000004 if os.name == 'nt' else 0,
                # Whitelist rather than a deny-list: no application secrets in child env.
                env=dict({k:v for k,v in os.environ.items() if k.upper() in {
                    'PATH','SYSTEMROOT','WINDIR','TEMP','TMP','USERPROFILE','LOCALAPPDATA',
                    'APPDATA','PROGRAMDATA','HOMEDRIVE','HOMEPATH','SYSTEMDRIVE',
                    'PYTHONIOENCODING','HF_HUB_DISABLE_TELEMETRY'}}, HF_HUB_OFFLINE='1'),
            )
            job = _prepare_worker(proc)
            out, _ = await asyncio.wait_for(proc.communicate(audio), timeout=int(settings.stt_timeout_seconds))
        except asyncio.TimeoutError:
            if job: job.close()
            await _stop_worker(proc)
            raise STTUnavailable('STT_TIMEOUT') from None
        except asyncio.CancelledError:
            if job: job.close()
            # Keep process termination shielded during shutdown, then re-raise.
            cleanup = asyncio.create_task(_stop_worker(proc))
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                # A second cancellation must not lose track of the cleanup task.
                cleanup.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
            raise
        except Exception as exc:
            if job: job.close()
            await _stop_worker(proc)
            raise STTUnavailable('STT_WORKER_UNAVAILABLE') from exc
        finally:
            if job: job.close()
        if proc.returncode != 0:
            # The worker reports a sanitized error code in stdout.
            try:
                parse_result(out)
            except STTUnavailable as exc:
                raise exc
            raise STTUnavailable('STT_WORKER_FAILED')
        return parse_result(out)
