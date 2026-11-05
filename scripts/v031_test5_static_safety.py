from pathlib import Path


def main():
    ai = Path("app/ai_providers.py").read_text(encoding="utf-8")
    cfg = Path("app/config.py").read_text(encoding="utf-8")
    domain = Path("app/domain.py").read_text(encoding="utf-8")
    notif = Path("app/notifications.py").read_text(encoding="utf-8")
    agenda = Path("app/agenda.py").read_text(encoding="utf-8")
    ui = Path("app/notification_ui.py").read_text(encoding="utf-8")
    assert 'deepseek-flash' in cfg
    assert 'response_format' in ai and 'json_object' in ai
    assert 'thinking' in ai and 'disabled' in ai
    assert 'active_ai_provider' in ai
    assert 'import_commits' in domain
    assert 'attempt_count' in notif and 'notification_retry_stale_minutes' in notif
    assert 'legacy_holiday_suppression' in agenda
    assert 'aiprovider:deepseek' in ui and 'aiprovider:ollama' in ui
    # v0.7.2: equal access is intentional; never reinstate admin-only UI texts.
    assert 'shared_feature_allowed' in ui
    assert 'FAMILY_EQUAL_ACCESS' in cfg
    assert 'Переключать ИИ может только администратор' not in ui
    print("V031_TEST5_STATIC_SAFETY=PASS")

if __name__ == "__main__":
    main()
