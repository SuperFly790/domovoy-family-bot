from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator
import re




def _normalize_hhmm(value: str | None) -> str | None:
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    # Accept common model outputs such as 17, 17.00, 9:30 and ISO datetimes,
    # but store only canonical 24h HH:MM.
    iso = re.search(r"T(\d{1,2}):(\d{2})(?::\d{2})?", raw)
    if iso:
        raw = f"{iso.group(1)}:{iso.group(2)}"
    m = re.fullmatch(r"(\d{1,2})(?:[:.](\d{2}))?", raw)
    if not m:
        return raw
    hour = int(m.group(1))
    minute = int(m.group(2) or 0)
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return raw
    return f"{hour:02d}:{minute:02d}"


class IntentType(str, Enum):
    QUERY_AGENDA = "query_agenda"
    QUERY_WEEK = "query_week"
    QUERY_HOLIDAYS = "query_holidays"
    QUERY_NEXT_ACTIVITY = "query_next_activity"
    QUERY_CHANGES = "query_changes"
    QUERY_HISTORY = "query_history"
    CREATE_EVENT = "create_event"
    CREATE_RECURRING = "create_recurring"
    CANCEL_EVENT = "cancel_event"
    RESCHEDULE_EVENT = "reschedule_event"
    ADD_HOLIDAY = "add_holiday"
    CLEAR_SCHEDULE = "clear_schedule"
    EDIT_SCHEDULE_ITEM = "edit_schedule_item"
    GENERAL_QUESTION = "general_question"
    UNKNOWN = "unknown"


class ExtractedIntent(BaseModel):
    intent: IntentType
    person: str | None = None
    category: str | None = None
    title: str | None = None
    date_expression: str | None = None
    end_date_expression: str | None = None
    valid_until_expression: str | None = None
    start_time: str | None = Field(default=None, description="HH:MM 24h if unambiguous")
    end_time: str | None = Field(default=None, description="HH:MM 24h if unambiguous")
    weekday: int | None = Field(default=None, ge=0, le=6, description="0=Monday ... 6=Sunday")
    weekdays: list[int] = Field(default_factory=list, description="0=Monday ... 6=Sunday")
    sequence_no: int | None = Field(default=None, ge=1, le=20)
    location: str | None = None
    notes: str | None = None
    ambiguity_reason: str | None = None
    original_reference: str | None = None
    edit_scope: Literal["occurrence", "series"] | None = None
    source_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    source_provenance: str | None = None
    source_evidence: str | None = Field(default=None, max_length=240)


    @field_validator("person", mode="before")
    @classmethod
    def _person_must_be_scalar(cls, value):
        if value is None:
            return None
        if isinstance(value, (list, tuple)):
            if len(value) == 1:
                value = value[0]
            else:
                return None
        raw = str(value).strip()
        # Models sometimes copy Python-style examples such as "['Тимур']".
        m = re.fullmatch(r"\[\s*['\"]([^'\"]+)['\"]\s*\]", raw)
        if m:
            raw = m.group(1).strip()
        if raw.casefold() in {"—", "-", "нет", "none", "null", "не указан", "неизвестно"}:
            return None
        return raw or None

    @field_validator("weekdays")
    @classmethod
    def _unique_weekdays(cls, value: list[int]) -> list[int]:
        clean = sorted({int(v) for v in value if 0 <= int(v) <= 6})
        return clean

    @field_validator("start_time", "end_time", mode="before")
    @classmethod
    def _times_to_hhmm(cls, value: str | None) -> str | None:
        return _normalize_hhmm(value)


class MessagePlan(BaseModel):
    """Untrusted model output: only code may validate and commit a proposal."""
    actions: list[ExtractedIntent] = Field(min_length=1, max_length=12)


class ProposalPayload(BaseModel):
    intent: ExtractedIntent
    resolved_date: str | None = None
    resolved_end_date: str | None = None
    resolved_valid_until: str | None = None
    validation_status: Literal["SAFE", "NEEDS_CONFIRMATION", "AMBIGUOUS", "CONFLICT", "REJECT"]
    validation_notes: list[str] = Field(default_factory=list)
    target_type: Literal["event", "template"] | None = None
    target_id: int | None = None
    target_summary: str | None = None
    # Immutable preview snapshot checked inside the same transaction as commit.
    target_before: dict[str, Any] | None = None


class BatchSourceType(str, Enum):
    PHOTO = "photo"
    IMAGE_DOCUMENT = "image_document"
    PDF_TEXT = "pdf_text"
    PDF_SCAN = "pdf_scan"
    TEXT = "text"


class ImportedRecord(BaseModel):
    kind: Literal["event", "recurring", "holiday"] = "recurring"
    person: str | None = None
    category: str | None = None
    title: str
    date_expression: str | None = None
    end_date_expression: str | None = None
    valid_until_expression: str | None = None
    start_time: str | None = None
    end_time: str | None = None
    weekday: int | None = Field(default=None, ge=0, le=6)
    weekdays: list[int] = Field(default_factory=list)
    sequence_no: int | None = Field(default=None, ge=1, le=20)
    location: str | None = None
    notes: str | None = None
    confidence: float | None = Field(default=None, ge=0.0, le=1.0, description="Heuristic extraction confidence, not a calibrated probability")
    provenance: str | None = None
    source_evidence: str | None = Field(default=None, max_length=240)


    @field_validator("person", mode="before")
    @classmethod
    def _import_person_must_be_scalar(cls, value):
        if value is None:
            return None
        if isinstance(value, (list, tuple)):
            if len(value) == 1:
                value = value[0]
            else:
                return None
        raw = str(value).strip()
        m = re.fullmatch(r"\[\s*['\"]([^'\"]+)['\"]\s*\]", raw)
        if m:
            raw = m.group(1).strip()
        return raw or None

    @field_validator("start_time", "end_time", mode="before")
    @classmethod
    def _times_to_hhmm(cls, value: str | None) -> str | None:
        return _normalize_hhmm(value)

    @field_validator("weekdays")
    @classmethod
    def _unique_import_weekdays(cls, value: list[int]) -> list[int]:
        return sorted({int(v) for v in value if 0 <= int(v) <= 6})


class BatchExtraction(BaseModel):
    document_type: str = "unknown"
    provenance: str | None = None
    inferred_person: str | None = None
    records: list[ImportedRecord] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    summary: str | None = None


class VisualTranscription(BaseModel):
    document_type: str = "unknown"
    text: str = ""
    warnings: list[str] = Field(default_factory=list)


class BatchProposalPayload(BaseModel):
    proposal_kind: Literal["batch"] = "batch"
    source_type: BatchSourceType
    source_summary: str | None = None
    items: list[ProposalPayload]
    validation_status: Literal["SAFE", "NEEDS_CONFIRMATION", "AMBIGUOUS", "CONFLICT", "REJECT"]
    validation_notes: list[str] = Field(default_factory=list)
    import_mode: Literal["add", "replace"] = "add"
    recipient_person_id: int | None = None
    category_key: str | None = None
    replacement_scope: dict[str, Any] = Field(default_factory=dict)
    impact_summary: str | None = None
    # Server-side selection metadata. Does not constitute consent to persist membership.
    bmx_group_selection: dict[str, str] | None = None


class SingleProposalEnvelope(BaseModel):
    proposal_kind: Literal["single"] = "single"
    payload: ProposalPayload


class ConversationState(BaseModel):
    chat_id: int
    user_id: int
    last_person: str | None = None
    last_date_context: str | None = None
    last_topic: str | None = None
    last_category: str | None = None
    draft_json: str | None = None
    explicit_context_json: str | None = None
    updated_at: str | None = None

