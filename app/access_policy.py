"""Effective Telegram capability checks for family collaboration.

Only explicitly allowlisted Telegram user IDs get access.  The legacy users.role
column remains descriptive for existing DB records, not an implicit ACL.
Infrastructure/admin credential management is NOT exposed through this module.
"""
from __future__ import annotations

from typing import Any

from .config import get_settings


def family_member_allowed(user_id: int | None, settings: Any = None) -> bool:
    config = settings if settings is not None else get_settings()
    return isinstance(user_id, int) and user_id > 0 and user_id in config.allowed_ids


def shared_feature_allowed(user_id: int | None, settings: Any = None) -> bool:
    """Shared calendar, content management, user-visible diagnostics and AI control.

    FAMILY_EQUAL_ACCESS defaults to True.  Disabling it restores the historical
    admin boundary for administrative UI actions, without removing users' own
    calendar, editing and notification capabilities.
    """
    config = settings if settings is not None else get_settings()
    return family_member_allowed(user_id, config) and (
        config.family_equal_access or user_id in config.admin_ids
    )


def admin_feature_allowed(user_id: int | None, settings: Any = None) -> bool:
    """Require an explicitly allowlisted administrator for global settings."""
    config = settings if settings is not None else get_settings()
    return family_member_allowed(user_id, config) and user_id in config.admin_ids


def proposal_action_allowed(
    user_id: int | None,
    requester_id: int,
    *,
    role: str | None = None,
    settings: Any = None,
) -> bool:
    """Users can approve any shared proposal in equal-access mode.

    With equal access off, preserve original behaviour, including child role.
    """
    config = settings if settings is not None else get_settings()
    if not family_member_allowed(user_id, config):
        return False
    if config.family_equal_access:
        return True
    if user_id not in {requester_id, config.admin_user_id}:
        return False
    return role != "child" or user_id in config.admin_ids
