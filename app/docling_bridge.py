from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .config import get_settings


@dataclass
class DoclingResult:
    ok: bool
    text: str = ""
    warnings: list[str] | None = None
    error: str | None = None


def _resolve_python(raw: str) -> Path:
    p = Path(raw)
    if not p.is_absolute():
        p = Path.cwd() / p
    return p


def docling_available() -> bool:
    settings = get_settings()
    if not settings.docling_enabled:
        return False
    return _resolve_python(settings.docling_python).exists()


def extract_with_docling(path: Path) -> DoclingResult:
    """Run Docling in an isolated venv/subprocess so its ML deps cannot destabilize the bot venv."""
    settings = get_settings()
    if not settings.docling_enabled:
        return DoclingResult(False, warnings=["Docling отключён настройкой."])
    py = _resolve_python(settings.docling_python)
    if not py.exists():
        return DoclingResult(False, warnings=["Docling не установлен; используется обычный fallback."])
    cmd = [str(py), str(Path(__file__).resolve().parents[1] / "scripts" / "docling_extract.py"), str(path)]
    # Fail-closed environment: no bot credentials, proxies, or cloud API keys.
    allowed_env = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE",
                   "TEMP", "TMP", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
                   "PROGRAMDATA", "CUDA_VISIBLE_DEVICES"}
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed_env}
    env["PYTHONNOUSERSITE"] = "1"
    env["DOCLING_MAX_CHARS"] = str(settings.docling_max_chars)
    env["DOCLING_OCR_LANGS"] = settings.docling_ocr_langs
    try:
        cp = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=settings.docling_timeout_seconds,
            env=env,
        )
    except subprocess.TimeoutExpired:
        return DoclingResult(False, error="timeout", warnings=[f"Docling превысил лимит {settings.docling_timeout_seconds} c."])
    except OSError as exc:
        return DoclingResult(False, error=type(exc).__name__, warnings=["Не удалось запустить изолированный Docling."])
    if cp.returncode != 0:
        return DoclingResult(False, error="docling_subprocess_failed",
                             warnings=["Docling завершился с ошибкой; использую резервный путь."])
    try:
        payload = json.loads((cp.stdout or "").strip())
    except json.JSONDecodeError:
        return DoclingResult(False, error="invalid-json", warnings=["Docling вернул некорректный результат; использую резервный путь."])
    if not payload.get("ok"):
        return DoclingResult(False, error="docling_conversion_failed",
                             warnings=["Docling не обработал документ; используется резервный путь."])
    return DoclingResult(True, text=str(payload.get("text") or ""), warnings=list(payload.get("warnings") or []))
