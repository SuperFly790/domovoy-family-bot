from __future__ import annotations

from datetime import date

from app.categories import category_key_for_value, category_marker
from app.intent_router import fast_clear_intent, fast_period_intent
from app.models import IntentType
from app.periods import inclusive_days, parse_period_range


def main() -> None:
    people = ["Тимур", "Нина", "Серёжа", "Оля", "Семья"]

    assert category_key_for_value("Отпуск") == "vacation"
    assert category_key_for_value("Каникулы") == "school_holiday"
    assert category_key_for_value("школьные каникулы") == "school_holiday"
    # Explicit old alias remains back-compatible.
    assert category_key_for_value("каникулы семьи") == "vacation"
    assert category_marker("Каникулы") == "🔵"

    r = parse_period_range("с 12 по 25 октября 2026", date(2026, 10, 7))
    assert r == ("2026-10-12", "2026-10-25")
    assert inclusive_days(*r) == 14

    r = parse_period_range("две недели с 3 ноября", date(2026, 10, 7))
    assert r == ("2026-11-03", "2026-11-16")
    assert inclusive_days(*r) == 14

    v = fast_period_intent("У Оли отпуск с 3 по 15 ноября 2026", people, {})
    assert v and v.intent == IntentType.CREATE_EVENT
    assert v.person == "Оля"
    assert v.category == "Отпуск"
    assert v.date_expression == "2026-11-03"
    assert v.end_date_expression == "2026-11-15"

    h = fast_period_intent("Каникулы у Тимура с 26 октября по 1 ноября", people, {})
    assert h and h.intent == IntentType.CREATE_EVENT
    assert h.person == "Тимур"
    assert h.category == "Каникулы"

    c = fast_clear_intent("Удали всё расписание Тимура", people)
    assert c and c.intent == IntentType.CLEAR_SCHEDULE and c.category is None

    c = fast_clear_intent("Удали все каникулы Тимура", people)
    assert c and c.intent == IntentType.CLEAR_SCHEDULE
    assert c.category == "Каникулы"

    c = fast_clear_intent("Удали все отпуска Оли", people)
    assert c and c.intent == IntentType.CLEAR_SCHEDULE
    assert c.category == "Отпуск"

    print("V031_TEST4_PERIOD_SMOKE=PASS")


if __name__ == "__main__":
    main()
