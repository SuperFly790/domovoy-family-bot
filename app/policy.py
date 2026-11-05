from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from .models import BatchProposalPayload, ExtractedIntent, IntentType


class ActionOrigin(str, Enum):
    USER_TEXT = "user_text"
    DOCUMENT = "document"
    PHOTO = "photo"
    SYSTEM = "system"


class GateDecision(str, Enum):
    ALLOW = "ALLOW"
    ASK = "ASK"
    DENY = "DENY"


@dataclass(frozen=True)
class GateResult:
    decision: GateDecision
    reason: str


_QUERY_INTENTS = {
    IntentType.QUERY_AGENDA,
    IntentType.QUERY_WEEK,
    IntentType.QUERY_HOLIDAYS,
    IntentType.QUERY_NEXT_ACTIVITY,
    IntentType.QUERY_CHANGES,
    IntentType.QUERY_HISTORY,
    IntentType.GENERAL_QUESTION,
}
_MUTATION_INTENTS = {
    IntentType.CREATE_EVENT,
    IntentType.CREATE_RECURRING,
    IntentType.CANCEL_EVENT,
    IntentType.RESCHEDULE_EVENT,
    IntentType.ADD_HOLIDAY,
    IntentType.CLEAR_SCHEDULE,
    IntentType.EDIT_SCHEDULE_ITEM,
}


def gate_intent(intent: ExtractedIntent, origin: ActionOrigin = ActionOrigin.USER_TEXT) -> GateResult:
    """Deterministic action gate. The model never decides permission/commit policy."""
    if intent.intent in _QUERY_INTENTS:
        return GateResult(GateDecision.ALLOW, "read-only")
    if intent.intent in _MUTATION_INTENTS:
        return GateResult(GateDecision.ASK, "calendar mutation requires explicit confirmation")
    if intent.intent == IntentType.UNKNOWN:
        return GateResult(GateDecision.DENY, "unknown intent")
    return GateResult(GateDecision.DENY, "unsupported intent")


def gate_batch(payload: BatchProposalPayload, *, origin: ActionOrigin = ActionOrigin.DOCUMENT) -> GateResult:
    """Imported documents/photos are untrusted input and can never auto-commit."""
    if payload.validation_status in {"REJECT", "CONFLICT"}:
        return GateResult(GateDecision.DENY, f"batch status={payload.validation_status}")
    if not payload.items:
        return GateResult(GateDecision.DENY, "empty batch")
    return GateResult(GateDecision.ASK, f"untrusted {origin.value} batch requires human confirmation")
