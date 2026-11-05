from __future__ import annotations

import asyncio
import base64
import json
import random
import time
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from .config import get_settings
from .access_policy import admin_feature_allowed
from .db import get_runtime_setting, record_ai_usage, set_runtime_setting, delete_runtime_setting


VALID_PROVIDERS = {"ollama", "deepseek", "gemini", "off"}


class AIResponseInvalid(RuntimeError):
    """A model returned invalid or schema-incompatible structured content."""


class AIResponseTruncated(AIResponseInvalid):
    """A structured response ended before its JSON was complete."""


@dataclass(frozen=True)
class ProviderStatus:
    provider: str
    configured: bool
    reachable: bool
    model: str
    detail: str = ""


class AIProvider(Protocol):
    name: str
    async def chat_json(self, system: str, user_text: str, schema: dict[str, Any], *, images: list[bytes] | None = None, max_tokens: int = 1200, purpose: str = "structured_chat") -> str: ...
    async def chat_text(self, system: str, user_text: str, *, max_tokens: int = 900, purpose: str = "text_chat") -> str: ...
    async def status(self, *, live: bool = True) -> ProviderStatus: ...


def _usage_fields(data: dict[str, Any]) -> tuple[int, int, int, int]:
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    input_tokens = int(data.get("prompt_eval_count") or usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
    output_tokens = int(data.get("eval_count") or usage.get("completion_tokens") or usage.get("output_tokens") or 0)
    details = usage.get("prompt_tokens_details") if isinstance(usage.get("prompt_tokens_details"), dict) else {}
    cache_hit = int(usage.get("prompt_cache_hit_tokens") or details.get("cached_tokens") or 0)
    cache_miss = int(usage.get("prompt_cache_miss_tokens") or max(0, input_tokens - cache_hit))
    return input_tokens, output_tokens, cache_hit, cache_miss


async def _record(provider: str, model: str, purpose: str, data: dict[str, Any], image_count: int, elapsed_ms: int) -> None:
    try:
        i, o, h, m = _usage_fields(data)
        await record_ai_usage(provider=provider, model=model, purpose=purpose, input_tokens=i, output_tokens=o, cache_hit_tokens=h, cache_miss_tokens=m, image_count=image_count, latency_ms=elapsed_ms)
    except Exception:
        pass


def _http_client(*, timeout: float | None = None) -> httpx.AsyncClient:
    settings = get_settings()
    kwargs: dict[str, Any] = {
        "timeout": httpx.Timeout(
            timeout or settings.ai_request_timeout_seconds,
            connect=settings.ai_connect_timeout_seconds,
        ),
        "verify": True,
        "trust_env": False,
    }
    if settings.ai_http_proxy.strip():
        kwargs["proxy"] = settings.ai_http_proxy.strip()
    return httpx.AsyncClient(**kwargs)


class OllamaProvider:
    name = "ollama"

    async def _post(self, payload: dict[str, Any], *, purpose: str, image_count: int = 0) -> dict[str, Any]:
        settings = get_settings()
        started = time.perf_counter()
        async with _http_client(timeout=settings.ollama_timeout_seconds) as client:
            response = await client.post(f"{settings.ollama_url.rstrip('/')}/api/chat", json=payload)
            response.raise_for_status()
            data = response.json()
        await _record("ollama", str(payload.get("model") or settings.ollama_model), purpose, data, image_count, int((time.perf_counter()-started)*1000))
        return data

    def _opts(self, max_tokens: int, temperature: float = 0.0) -> dict[str, Any]:
        s = get_settings()
        return {"temperature": temperature, "num_predict": max_tokens, "num_ctx": s.ollama_num_ctx}

    async def chat_json(self, system: str, user_text: str, schema: dict[str, Any], *, images: list[bytes] | None = None, max_tokens: int = 1200, purpose: str = "structured_chat") -> str:
        s = get_settings()
        msg: dict[str, Any] = {"role": "user", "content": user_text}
        if images:
            msg["images"] = [base64.b64encode(x).decode("ascii") for x in images]
        model = s.vision_model if images else s.ollama_model
        payload = {"model": model, "messages": [{"role":"system","content":system}, msg], "format": schema, "stream": False, "think": False, "keep_alive": "0" if images else "30m", "options": self._opts(max_tokens)}
        data = await self._post(payload, purpose=purpose, image_count=len(images or []))
        return str(data["message"]["content"])

    async def chat_text(self, system: str, user_text: str, *, max_tokens: int = 900, purpose: str = "text_chat") -> str:
        s = get_settings()
        payload = {"model": s.ollama_model, "messages": [{"role":"system","content":system},{"role":"user","content":user_text}], "stream": False, "think": False, "keep_alive":"30m", "options": self._opts(max_tokens, 0.2)}
        data = await self._post(payload, purpose=purpose)
        return str(data["message"]["content"]).strip()

    async def status(self, *, live: bool = True) -> ProviderStatus:
        s = get_settings()
        if not live:
            return ProviderStatus("ollama", True, False, s.ollama_model, "configured")
        try:
            async with _http_client(timeout=5.0) as client:
                r = await client.get(f"{s.ollama_url.rstrip('/')}/api/tags")
                r.raise_for_status()
                data = r.json()
            names = {str(x.get("name")) for x in data.get("models", []) if isinstance(x, dict)}
            required = {s.ollama_model, s.vision_model}
            missing = sorted(x for x in required if x not in names)
            return ProviderStatus("ollama", True, not missing, s.ollama_model, "missing: " + ", ".join(missing) if missing else "ok")
        except Exception:
            return ProviderStatus("ollama", True, False, s.ollama_model, "unreachable")


def _image_mime(data: bytes) -> str:
    """Detect supported image formats from magic bytes, never from extension.

    The app/media.py normalizer normally emits JPEG, but direct provider calls
    can supply PNG or WebP. Unknown/unsupported encodings fail closed instead
    of being falsely labelled JPEG. Do not log the raw bytes.
    """
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    raise ValueError("Unsupported image format for DeepSeek vision; normalize to JPEG/PNG first")


class DeepSeekProvider:
    name = "deepseek"

    def _messages(self, system: str, user_text: str, images: list[bytes] | None = None) -> list[dict[str, Any]]:
        if not images:
            user: dict[str, Any] = {"role":"user", "content":user_text}
        else:
            blocks: list[dict[str, Any]] = [{"type":"text", "text":user_text}]
            for raw in images:
                mime_type = _image_mime(raw)
                b64 = base64.b64encode(raw).decode("ascii")
                blocks.append({"type":"image_url", "image_url":{"url":f"data:{mime_type};base64,{b64}", "detail":"original"}})
            user = {"role":"user", "content":blocks}
        return [{"role":"system", "content":system}, user]

    async def _post(self, payload: dict[str, Any], *, purpose: str, image_count: int = 0) -> dict[str, Any]:
        s = get_settings()
        if not s.cloud_ai_consent: raise PermissionError("Cloud AI consent required")
        if not s.deepseek_api_key.strip():
            raise RuntimeError("DeepSeek API key is not configured")
        headers = {"Authorization": f"Bearer {s.deepseek_api_key.strip()}", "Content-Type":"application/json"}
        attempts = max(1, int(s.ai_max_retries) + 1)
        last_error: Exception | None = None
        for attempt in range(attempts):
            started = time.perf_counter()
            try:
                async with _http_client() as client:
                    r = await client.post(f"{s.deepseek_base_url.rstrip('/')}/chat/completions", headers=headers, json=payload)
                if r.status_code in {401,403}:
                    raise RuntimeError("DeepSeek authentication failed")
                if r.status_code == 429 or 500 <= r.status_code < 600:
                    if attempt >= attempts - 1:
                        raise RuntimeError(f"DeepSeek temporarily unavailable ({r.status_code})")
                    retry_after = r.headers.get("Retry-After")
                    try:
                        wait = float(retry_after) if retry_after else s.ai_backoff_seconds * (2 ** attempt)
                    except ValueError:
                        wait = s.ai_backoff_seconds * (2 ** attempt)
                    await asyncio.sleep(min(30.0, max(0.2, wait) + random.random()*0.25))
                    continue
                r.raise_for_status()
                data = r.json()
                await _record("deepseek", str(payload.get("model") or s.deepseek_model), purpose, data, image_count, int((time.perf_counter()-started)*1000))
                return data
            except (httpx.TimeoutException, httpx.NetworkError) as exc:
                last_error = exc
                if attempt >= attempts - 1:
                    break
                await asyncio.sleep(min(30.0, s.ai_backoff_seconds * (2 ** attempt) + random.random()*0.25))
        raise RuntimeError("DeepSeek network request failed") from last_error

    async def chat_json(self, system: str, user_text: str, schema: dict[str, Any], *, images: list[bytes] | None = None, max_tokens: int = 1200, purpose: str = "structured_chat") -> str:
        s = get_settings()
        schema_text = json.dumps(schema, ensure_ascii=False, separators=(",", ":"))
        system_with_schema = system + "\n\nВерни только валидный JSON. JSON должен соответствовать этой JSON Schema:\n" + schema_text
        payload: dict[str, Any] = {
            "model": (s.deepseek_vision_model or s.deepseek_model) if images else s.deepseek_model,
            "messages": self._messages(system_with_schema, user_text, images),
            "response_format": {"type":"json_object"},
            "stream": False,
            "max_tokens": max_tokens,
            "thinking": {"type": "disabled" if s.deepseek_thinking.casefold() != "enabled" else "enabled"},
        }
        data = await self._post(payload, purpose=purpose, image_count=len(images or []))
        choices = data.get("choices") or []
        if not choices:
            raise AIResponseInvalid('DEEPSEEK_NO_CHOICES')
        if choices[0].get('finish_reason') == 'length':
            raise AIResponseTruncated('DEEPSEEK_OUTPUT_TRUNCATED')
        content = ((choices[0].get("message") or {}).get("content"))
        if not isinstance(content, str) or not content.strip():
            raise AIResponseInvalid('DEEPSEEK_EMPTY_CONTENT')
        try:
            parsed = json.loads(content)
        except (TypeError, ValueError):
            raise AIResponseInvalid('DEEPSEEK_INVALID_JSON') from None
        if not isinstance(parsed, dict):
            raise AIResponseInvalid('DEEPSEEK_JSON_NOT_OBJECT')
        return content

    async def chat_text(self, system: str, user_text: str, *, max_tokens: int = 900, purpose: str = "text_chat") -> str:
        s = get_settings()
        payload = {"model":s.deepseek_model,"messages":self._messages(system,user_text),"stream":False,"max_tokens":max_tokens,"thinking":{"type":"disabled"}}
        data = await self._post(payload, purpose=purpose)
        choices = data.get("choices") or []
        if not choices:
            raise RuntimeError("DeepSeek returned no choices")
        content = ((choices[0].get("message") or {}).get("content"))
        if not isinstance(content, str) or not content.strip():
            raise RuntimeError("DeepSeek returned empty content")
        return content.strip()

    async def status(self, *, live: bool = True) -> ProviderStatus:
        s = get_settings()
        configured = bool(s.deepseek_api_key.strip())
        if not configured:
            return ProviderStatus("deepseek", False, False, s.deepseek_model, "API key missing")
        if not live:
            return ProviderStatus("deepseek", True, False, s.deepseek_model, "configured")
        try:
            headers = {"Authorization": f"Bearer {s.deepseek_api_key.strip()}"}
            async with _http_client(timeout=10.0) as client:
                r = await client.get(f"{s.deepseek_base_url.rstrip('/')}/models", headers=headers)
            if r.status_code in {401,403}:
                return ProviderStatus("deepseek", True, False, s.deepseek_model, "authentication failed")
            r.raise_for_status()
            data = r.json()
            names = {str(x.get("id")) for x in data.get("data", []) if isinstance(x, dict)}
            ok = s.deepseek_model in names
            return ProviderStatus("deepseek", True, ok, s.deepseek_model, "ok" if ok else "model unavailable")
        except Exception:
            return ProviderStatus("deepseek", True, False, s.deepseek_model, "unreachable")


class GeminiProvider:
    """Gemini OpenAI-compatible HTTPS transport; no DeepSeek-only request fields.

    Contract: returns raw JSON string for existing Pydantic/domain validators.
    Remote errors and secrets must not appear in bot messages or logs.
    """
    name = "gemini"
    URL = "https://generativelanguage.googleapis.com/v1beta/openai"

    async def _post(self, payload: dict[str, Any], *, purpose: str, image_count: int = 0) -> dict[str, Any]:
        s = get_settings()
        if not s.cloud_ai_consent:
            raise PermissionError("Cloud AI consent required")
        if not s.gemini_api_key.strip():
            raise RuntimeError("Gemini API key missing")
        headers = {"Authorization": f"Bearer {s.gemini_api_key.strip()}", "Content-Type": "application/json"}
        attempts = max(1, int(s.ai_max_retries) + 1)
        last_error: Exception | None = None
        for attempt in range(attempts):
            started = time.perf_counter()
            try:
                async with _http_client() as client:
                    response = await client.post(self.URL + "/chat/completions", headers=headers, json=payload)
                if response.status_code in (401, 403):
                    raise RuntimeError("Gemini authentication or API access denied")
                if response.status_code in (429, 500, 502, 503, 504):
                    if attempt == attempts - 1:
                        raise RuntimeError("Gemini temporarily unavailable")
                    retry_after = response.headers.get('Retry-After')
                    try:
                        delay = float(retry_after) if retry_after else s.ai_backoff_seconds * (2 ** attempt)
                    except (ValueError, OverflowError):
                        delay = s.ai_backoff_seconds * (2 ** attempt)
                    await asyncio.sleep(min(30.0, max(0.2, delay) + random.random() * 0.25))
                    continue
                # Avoid exposing provider response body: it can contain user text or diagnostics.
                if response.status_code >= 400:
                    raise RuntimeError(f"Gemini request rejected (HTTP {response.status_code})")
                data = response.json()
                if not isinstance(data, dict):
                    raise AIResponseInvalid("GEMINI_INVALID_RESPONSE")
                await _record("gemini", str(payload.get('model') or s.gemini_model), purpose, data, image_count,
                              int((time.perf_counter() - started) * 1000))
                return data
            except (httpx.TimeoutException, httpx.NetworkError) as exc:
                last_error = exc
                if attempt == attempts - 1:
                    break
                await asyncio.sleep(min(30.0, s.ai_backoff_seconds * (2 ** attempt) + random.random() * 0.25))
        raise RuntimeError("Gemini network request failed") from None

    @staticmethod
    def _messages(system: str, user_text: str, images: list[bytes] | None = None) -> list[dict[str, Any]]:
        if not images:
            content: Any = user_text
        else:
            content = [{"type": "text", "text": user_text}]
            for raw in images:
                mime = _image_mime(raw)
                b64 = base64.b64encode(raw).decode('ascii')
                content.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
        return [{"role": "system", "content": system}, {"role": "user", "content": content}]

    @staticmethod
    def _content(data: dict[str, Any], *, structured: bool) -> str:
        choices = data.get('choices')
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise AIResponseInvalid('GEMINI_NO_CHOICES')
        finish = choices[0].get('finish_reason')
        if finish in ('length', 'max_tokens'):
            raise AIResponseTruncated('GEMINI_OUTPUT_TRUNCATED')
        if finish not in ('stop', None):
            raise AIResponseInvalid('GEMINI_FINISH_REJECTED')
        msg = choices[0].get('message')
        raw = msg.get('content') if isinstance(msg, dict) else None
        if not isinstance(raw, str) or not raw.strip():
            raise AIResponseInvalid('GEMINI_EMPTY_CONTENT')
        if structured:
            try:
                value = json.loads(raw)
            except ValueError:
                raise AIResponseInvalid('GEMINI_INVALID_JSON') from None
            if not isinstance(value, dict):
                raise AIResponseInvalid('GEMINI_JSON_NOT_OBJECT')
        return raw.strip()

    async def chat_json(self, system: str, user_text: str, schema: dict[str, Any], *, images: list[bytes] | None = None,
                        max_tokens: int = 1200, purpose: str = "structured_chat") -> str:
        s = get_settings()
        schema_str = json.dumps(schema, ensure_ascii=False, separators=(',', ':'))
        payload = {"model": s.gemini_model,
                   "messages": self._messages(system + "\n\nВерни только JSON-объект по JSON Schema:\n" + schema_str, user_text, images),
                   "response_format": {"type": "json_object"}, "max_tokens": max_tokens, "stream": False}
        result = await self._post(payload, purpose=purpose, image_count=len(images or []))
        return self._content(result, structured=True)

    async def chat_text(self, system: str, user_text: str, *, max_tokens: int = 900, purpose: str = "text_chat") -> str:
        s = get_settings()
        result = await self._post({"model": s.gemini_model, "messages": self._messages(system, user_text),
                                  "max_tokens": max_tokens, "stream": False}, purpose=purpose)
        return self._content(result, structured=False)

    async def status(self, *, live: bool = True) -> ProviderStatus:
        s = get_settings()
        if not s.gemini_api_key.strip():
            return ProviderStatus("gemini", False, False, s.gemini_model, "API key missing")
        if not s.cloud_ai_consent:
            return ProviderStatus("gemini", False, False, s.gemini_model, "consent required")
        if not live:
            return ProviderStatus("gemini", True, False, s.gemini_model, "configured")
        try:
            async with _http_client(timeout=10.0) as client:
                r = await client.get(self.URL + "/models", headers={"Authorization": f"Bearer {s.gemini_api_key.strip()}"})
            if r.status_code in (401, 403):
                return ProviderStatus("gemini", True, False, s.gemini_model, "authentication or API access denied")
            if r.status_code != 200:
                return ProviderStatus("gemini", True, False, s.gemini_model, "unreachable")
            data = r.json()
            models = data.get('data', []) if isinstance(data, dict) else []
            names = {m.get('id') for m in models if isinstance(m, dict)}
            ready = s.gemini_model in names
            return ProviderStatus("gemini", True, ready, s.gemini_model, "ok" if ready else "model not listed")
        except Exception:
            return ProviderStatus("gemini", True, False, s.gemini_model, "unreachable")


class DisabledProvider:
    name = 'off'
    async def chat_json(self, *args, **kwargs):
        raise RuntimeError('AI_DISABLED: use deterministic family/calendar menus')
    async def chat_text(self, *args, **kwargs):
        raise RuntimeError('AI_DISABLED')
    async def status(self, live=True):
        return ProviderStatus('off', True, True, '', 'disabled by user')


_PROVIDERS: dict[str, AIProvider] = {"ollama": OllamaProvider(), "deepseek": DeepSeekProvider(), "gemini": GeminiProvider()}


async def get_runtime_provider_name() -> str:
    s = get_settings()
    value = await get_runtime_setting("active_ai_provider")
    if value and value.casefold() in VALID_PROVIDERS:
        return value.casefold()
    return s.configured_ai_provider


async def get_active_provider() -> AIProvider:
    # Resolve once per operation. Switching affects subsequent operations only.
    name = await get_runtime_provider_name()
    if name == "off": return DisabledProvider()
    if name in {"deepseek", "gemini"} and not get_settings().cloud_ai_consent: raise PermissionError("Cloud AI consent required")
    return _PROVIDERS[name]


async def provider_status(name: str, *, live: bool = True) -> ProviderStatus:
    key = name.casefold().strip()
    if key == "off": return await DisabledProvider().status()
    if key in {"deepseek", "gemini"} and not get_settings().cloud_ai_consent: return ProviderStatus(key, False, False, "", "consent required")
    if key not in VALID_PROVIDERS:
        return ProviderStatus(key, False, False, "", "unknown provider")
    return await _PROVIDERS[key].status(live=live)


async def switch_runtime_provider(name: str, *, actor_user_id: int) -> ProviderStatus:
    if not admin_feature_allowed(actor_user_id):
        raise PermissionError("Administrator account required")
    key = name.casefold().strip()
    if key == "off": return await DisabledProvider().status()
    if key in {"deepseek", "gemini"} and not get_settings().cloud_ai_consent: return ProviderStatus(key, False, False, "", "consent required")
    if key not in VALID_PROVIDERS:
        raise ValueError("Unsupported provider")
    status = await provider_status(key, live=True)
    if not status.configured or not status.reachable:
        return status
    await set_runtime_setting("active_ai_provider", key, updated_by=actor_user_id)
    return status


async def reset_runtime_provider(*, actor_user_id: int | None = None) -> None:
    if not admin_feature_allowed(actor_user_id):
        raise PermissionError("Administrator account required")
    await delete_runtime_setting("active_ai_provider", updated_by=actor_user_id)
