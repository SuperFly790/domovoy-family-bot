"""Isolated CPU-only Whisper decoder. Audio is read from stdin; stdout JSON only.

No Telegram/DeepSeek/Ollama imports; no raw audio or transcript logging.
Requires separately installed faster-whisper + av. Model download on first use.
"""
from __future__ import annotations

import argparse
import io
import json
import sys


class WorkerError(Exception):
    pass


_MAX_TRANSCRIPT_CHARS = 12_000


def _send(ok: bool, *, text: str = '', error: str = '') -> None:
    data = {'ok': bool(ok)}
    if ok:
        data['text'] = text
    else:
        data['error'] = error
    sys.stdout.write(json.dumps(data, ensure_ascii=False, separators=(',', ':')) + '\n')
    sys.stdout.flush()


def _duration_checked_audio(raw: bytes, max_seconds: int) -> io.BytesIO:
    try:
        import av  # faster-whisper includes PyAV. Never trust Telegram duration alone.
    except ImportError as exc:
        raise WorkerError('STT_DEPENDENCY_MISSING') from exc
    elapsed = 0.0
    try:
        with av.open(io.BytesIO(raw)) as container:
            audio_streams = [s for s in container.streams if s.type == 'audio']
            if not audio_streams:
                raise WorkerError('STT_DECODE_FAILED')
            stream = audio_streams[0]
            for frame in container.decode(stream):
                rate = frame.sample_rate
                if not rate:
                    raise WorkerError('STT_DECODE_FAILED')
                elapsed += frame.samples / rate
                if elapsed > max_seconds:
                    raise WorkerError('STT_DURATION_EXCEEDED')
    except WorkerError:
        raise
    except Exception as exc:
        raise WorkerError('STT_DECODE_FAILED') from exc
    if elapsed <= 0:
        raise WorkerError('STT_EMPTY_SPEECH')
    return io.BytesIO(raw)


def run(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument('--model', required=True, choices=['tiny','base','small','medium','large-v2','large-v3','large-v3-turbo'])
    p.add_argument('--model-dir', required=True)
    p.add_argument('--language', choices=['ru','en','auto'], required=True)
    p.add_argument('--max-bytes', type=int, required=True)
    p.add_argument('--max-seconds', type=int, required=True)
    args = p.parse_args(argv)
    if not (1 <= args.max_bytes <= 20*1024*1024 and 5 <= args.max_seconds <= 600):
        _send(False, error='STT_INVALID_INPUT'); return 2
    raw = sys.stdin.buffer.read(args.max_bytes + 1)
    if not raw or len(raw) > args.max_bytes:
        _send(False, error='STT_INVALID_INPUT'); return 2
    try:
        audio = _duration_checked_audio(raw, args.max_seconds)
        try:
            from faster_whisper import WhisperModel
        except ImportError:
            raise WorkerError('STT_DEPENDENCY_MISSING') from None
        try:
            from pathlib import Path
            import hashlib
            storage=Path(args.model_dir).resolve()
            lock=storage/'model-lock.json'
            model_name=args.model
            if lock.exists():
                pinned=json.loads(lock.read_text(encoding='utf-8'))
                revision=pinned['revision']
                if len(revision)!=40 or any(c not in '0123456789abcdef' for c in revision):raise ValueError('invalid model revision')
                snapshot=storage/'models--Systran--faster-whisper-small'/'snapshots'/revision
                for name,expected in pinned['files'].items():
                    file=snapshot/name
                    if storage not in file.resolve().parents or hashlib.sha256(file.read_bytes()).hexdigest()!=expected:raise ValueError('model hash mismatch')
                model_name=str(snapshot)
            model = WhisperModel(model_name, device='cpu', compute_type='int8',
                                 download_root=args.model_dir)
        except OSError:
            # Includes inaccessible/corrupted filesystem, permission or disk errors.
            raise WorkerError('STT_MODEL_STORAGE_ERROR') from None
        except Exception:
            # Keep worker errors sanitized; no paths or credentials in stdout.
            raise WorkerError('STT_MODEL_UNAVAILABLE') from None
        # Explicit voice activity detection reduces hallucinations from silence.
        try:
            segments, _ = model.transcribe(audio, language=None if args.language=='auto' else args.language,
                                           vad_filter=True, beam_size=3, condition_on_previous_text=False)
            texts = []
            total_chars = 0
            for segment in segments:
                part = str(segment.text).strip()
                if not part:
                    continue
                total_chars += len(part) + (1 if texts else 0)
                if total_chars > _MAX_TRANSCRIPT_CHARS:
                    raise WorkerError('STT_TRANSCRIPT_TOO_LONG')
                texts.append(part)
            text = ' '.join(texts).strip()
        except WorkerError:
            raise
        except Exception:
            raise WorkerError('STT_RUNTIME_ERROR') from None
        if not text:
            raise WorkerError('STT_EMPTY_SPEECH')
        _send(True, text=text)
        return 0
    except WorkerError as exc:
        _send(False, error=str(exc)); return 2
    except Exception:
        _send(False, error='STT_RUNTIME_ERROR'); return 2


if __name__ == '__main__':
    sys.exit(run())
