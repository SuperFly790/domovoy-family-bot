from __future__ import annotations

from app.categories import category_marker, category_visual
from app.intent_router import fast_query_intent, fast_clear_intent, fast_edit_intent
from app.models import IntentType


def main() -> None:
    people = ["Тимур", "Нина", "Семья"]

    q = fast_query_intent("Что изменилось?", people, {})
    assert q and q.intent == IntentType.QUERY_CHANGES

    c = fast_clear_intent("Удали всё расписание Тимура", people)
    assert c and c.intent == IntentType.CLEAR_SCHEDULE and c.person == "Тимур"

    e = fast_edit_intent(
        "Измени место английского завтра на кабинет 315",
        people,
        {"explicit_context": {"person": "Тимур"}},
    )
    assert e and e.intent == IntentType.EDIT_SCHEDULE_ITEM
    assert e.original_reference == "английского"
    assert e.location == "кабинет 315"
    assert e.date_expression == "завтра"

    assert category_marker("Школа") == "🔵"
    assert category_marker("BMX") == "🟠"
    assert category_marker("Танцы") == "🟣"
    assert category_marker("Спорт") == "🟢"
    assert category_marker("Английский") == "🟡"
    assert "🏫" in category_visual("Школа")

    print("V031_TEST3_SMOKE=PASS")


if __name__ == "__main__":
    main()
