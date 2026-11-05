from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import os
from pydantic import Field, AliasChoices, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=os.environ.get("DOMOVOY_ENV_FILE", ".env"), extra="ignore")

    bot_token: str = Field(alias="BOT_TOKEN")
    admin_user_id: int = Field(alias="ADMIN_USER_ID")
    allowed_user_ids: str = Field(alias="ALLOWED_USER_IDS")
    # Identical family UI/actions for every explicitly allowlisted Telegram account.
    family_equal_access: bool = Field(default=False, alias="FAMILY_EQUAL_ACCESS")
    family_timezone: str = Field(default="Europe/Moscow", alias="FAMILY_TIMEZONE")
    morning_digest_time: str = Field(default="07:00", alias="MORNING_DIGEST_TIME")
    telegram_proxy_url: str = Field(default="", alias="TELEGRAM_PROXY_URL")

    # AI provider. Runtime Telegram setting may override this default.
    cloud_ai_consent: bool = Field(default=False, alias="CLOUD_AI_CONSENT")
    ai_send_recent_history: bool = Field(default=False, alias="AI_SEND_RECENT_HISTORY")
    ai_provider: str = Field(default="off", alias="AI_PROVIDER")
    ai_request_timeout_seconds: float = Field(default=90.0, alias="AI_REQUEST_TIMEOUT_SECONDS")
    ai_connect_timeout_seconds: float = Field(default=10.0, alias="AI_CONNECT_TIMEOUT_SECONDS")
    ai_max_retries: int = Field(default=2, alias="AI_MAX_RETRIES")
    ai_backoff_seconds: float = Field(default=1.5, alias="AI_BACKOFF_SECONDS")
    ai_http_proxy: str = Field(default="", validation_alias=AliasChoices("AI_HTTP_PROXY_URL", "AI_HTTP_PROXY"))

    # Gemini API key is stored only in the protected shared .env file.
    gemini_api_key: str = Field(default="", alias="GEMINI_API_KEY")
    gemini_model: str = Field(default="gemini-3.8-flash", alias="GEMINI_MODEL")
    deepseek_api_key: str = Field(default="", alias="DEEPSEEK_API_KEY")
    deepseek_base_url: str = Field(default="https://api.deepseek.com", alias="DEEPSEEK_BASE_URL")
    deepseek_model: str = Field(default="deepseek-flash", alias="DEEPSEEK_MODEL")
    deepseek_vision_model: str = Field(default="", alias="DEEPSEEK_VISION_MODEL")
    deepseek_thinking: str = Field(default="disabled", alias="DEEPSEEK_THINKING")
    ai_edit_v0811_enabled: bool = Field(default=False, alias="AI_EDIT_V0811_ENABLED")

    ollama_url: str = Field(default="http://127.0.0.1:11434", validation_alias=AliasChoices("OLLAMA_BASE_URL", "OLLAMA_URL"))
    ollama_model: str = Field(default="qwen3.5:9b-q8_0", validation_alias=AliasChoices("OLLAMA_TEXT_MODEL", "OLLAMA_MODEL"))
    ollama_vision_model: str = Field(default="qwen3-vl:8b", alias="OLLAMA_VISION_MODEL")
    ollama_num_ctx: int = Field(default=8192, alias="OLLAMA_NUM_CTX")
    ollama_timeout_seconds: float = Field(default=60.0, alias="OLLAMA_TIMEOUT_SECONDS")

    # HomeWeather: disabled for automatic delivery until owner opts in.
    weather_city: str = Field(default="Москва", alias="WEATHER_CITY")
    weather_latitude: float = Field(default=55.7558, alias="WEATHER_LATITUDE")
    weather_longitude: float = Field(default=37.6176, alias="WEATHER_LONGITUDE")
    weather_auto_send: bool = Field(default=False, alias="WEATHER_AUTO_SEND")
    weather_morning_time: str = Field(default="06:00", alias="WEATHER_MORNING_TIME")
    weather_met_user_agent: str = Field(default="", alias="WEATHER_MET_USER_AGENT")
    weather_yandex_api_key: str = Field(default="", alias="WEATHER_YANDEX_API_KEY")

    # Speech-to-text is a local, optional CPU worker, independent of DeepSeek.
    stt_enabled: bool = Field(default=False, alias="STT_ENABLED")
    stt_backend: str = Field(default="local", alias="STT_BACKEND")
    stt_python: str = Field(default="", alias="STT_PYTHON")
    stt_model: str = Field(default="small", alias="STT_MODEL")
    stt_model_dir: str = Field(default="", alias="STT_MODEL_DIR")
    stt_language: str = Field(default="ru", alias="STT_LANGUAGE")
    stt_max_duration_seconds: int = Field(default=180, alias="STT_MAX_DURATION_SECONDS")
    stt_max_upload_mb: int = Field(default=15, alias="STT_MAX_UPLOAD_MB")
    stt_timeout_seconds: int = Field(default=240, alias="STT_TIMEOUT_SECONDS")

    database_path: str = Field(default="./data/family.db", alias="DATABASE_PATH")
    attachments_dir: str = Field(default="./data/attachments", alias="ATTACHMENTS_DIR")
    digest_lookback_hours: int = Field(default=24, alias="DIGEST_LOOKBACK_HOURS")
    digest_retry_stale_minutes: int = Field(default=10, alias="DIGEST_RETRY_STALE_MINUTES")
    notification_retry_stale_minutes: int = Field(default=5, alias="NOTIFICATION_RETRY_STALE_MINUTES")
    notification_max_attempts: int = Field(default=5, alias="NOTIFICATION_MAX_ATTEMPTS")
    legacy_holiday_suppression: bool = Field(default=False, alias="LEGACY_HOLIDAY_SUPPRESSION")
    conversation_ttl_minutes: int = Field(default=30, alias="CONVERSATION_TTL_MINUTES")
    draft_ttl_minutes: int = Field(default=30, alias="DRAFT_TTL_MINUTES")
    allow_group_chats: bool = Field(default=False, alias="ALLOW_GROUP_CHATS")

    max_upload_mb: int = Field(default=15, alias="MAX_UPLOAD_MB")
    max_image_pixels: int = Field(default=20_000_000, alias="MAX_IMAGE_PIXELS")
    image_max_dim: int = Field(default=2000, alias="IMAGE_MAX_DIM")
    vision_max_images: int = Field(default=5, alias="VISION_MAX_IMAGES")
    attachment_retention_days: int = Field(default=7, alias="ATTACHMENT_RETENTION_DAYS")
    pdf_max_pages: int = Field(default=12, alias="PDF_MAX_PAGES")
    pdf_render_dpi: int = Field(default=144, alias="PDF_RENDER_DPI")
    pdf_vlm_max_pages: int = Field(default=6, alias="PDF_VLM_MAX_PAGES")
    batch_max_items: int = Field(default=80, alias="BATCH_MAX_ITEMS")
    natural_answers: bool = Field(default=True, alias="NATURAL_ANSWERS")

    # Optional isolated document-intelligence layer. The bot remains fully functional without it.
    docling_enabled: bool = Field(default=True, alias="DOCLING_ENABLED")
    docling_python: str = Field(default="./.venv-docling/Scripts/python.exe", alias="DOCLING_PYTHON")
    docling_timeout_seconds: int = Field(default=120, alias="DOCLING_TIMEOUT_SECONDS")
    docling_max_chars: int = Field(default=60000, alias="DOCLING_MAX_CHARS")
    docling_ocr_langs: str = Field(default="ru,en", alias="DOCLING_OCR_LANGS")
    low_confidence_threshold: float = Field(default=0.70, alias="LOW_CONFIDENCE_THRESHOLD")

    default_people: str = Field(default="", alias="DEFAULT_PEOPLE")

    @model_validator(mode="after")
    def validate_safety(self):
        from zoneinfo import ZoneInfo
        ZoneInfo(self.family_timezone)
        from .voice_stt import validate_stt_config
        validate_stt_config(self)
        from urllib.parse import urlsplit
        if self.ollama_url and urlsplit(self.ollama_url).hostname not in {'localhost','127.0.0.1','::1'} and not self.cloud_ai_consent:
            raise ValueError('Remote Ollama requires explicit external data consent')
        if self.ai_provider not in {"ollama", "deepseek", "gemini", "off"}:
            raise ValueError("Unknown AI_PROVIDER")
        if self.gemini_model and (not self.gemini_model.startswith('gemini-') or
                                  any(c not in 'abcdefghijklmnopqrstuvwxyz0123456789-._' for c in self.gemini_model)):
            raise ValueError("Invalid GEMINI_MODEL")
        if self.admin_user_id <= 0 or any(x <= 0 for x in self.allowed_ids):
            raise ValueError("Positive numeric Telegram IDs required")
        if not (-90 <= self.weather_latitude <= 90 and -180 <= self.weather_longitude <= 180):
            raise ValueError("Invalid weather coordinates")
        try:
            wh, wm = map(int, self.weather_morning_time.split(":"))
            if not (0 <= wh < 24 and 0 <= wm < 60):
                raise ValueError("Invalid WEATHER_MORNING_TIME")
        except (TypeError, ValueError) as exc:
            raise ValueError("Invalid WEATHER_MORNING_TIME") from exc
        h, m = self.digest_hour_minute
        if not (0 <= h < 24 and 0 <= m < 60):
            raise ValueError("Invalid digest time")
        return self

    @property
    def vision_model(self) -> str:
        return self.ollama_vision_model.strip() or "qwen3-vl:8b"

    @property
    def configured_ai_provider(self) -> str:
        value = (self.ai_provider or "ollama").strip().casefold()
        return value if value in {"ollama", "deepseek", "gemini", "off"} else "ollama"

    @property
    def admin_ids(self) -> set[int]:
        # Current project has one owner/admin; keeping this property makes the
        # runtime switch ready for a future multi-admin env without adding ACLs.
        return {self.admin_user_id}

    @property
    def allowed_ids(self) -> set[int]:
        ids = {int(x.strip()) for x in self.allowed_user_ids.split(",") if x.strip()}
        ids.add(self.admin_user_id)
        return ids

    @property
    def digest_hour_minute(self) -> tuple[int, int]:
        hour, minute = self.morning_digest_time.split(":", 1)
        return int(hour), int(minute)

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @property
    def default_people_list(self) -> list[str]:
        return [x.strip() for x in self.default_people.split(",") if x.strip()]

    def ensure_dirs(self) -> None:
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        Path(self.attachments_dir).mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.ensure_dirs()
    return settings
