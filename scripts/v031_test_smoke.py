from __future__ import annotations

from app.intent_router import fast_clear_intent, fast_edit_intent, fast_query_intent, fast_mutation_intent
from app.models import ExtractedIntent, IntentType


def main() -> None:
    people = ["Тимур", "Нина", "Семья"]

    x = fast_clear_intent("Удали всё расписание Тимура", people)
    assert x and x.intent == IntentType.CLEAR_SCHEDULE and x.person == "Тимур"
    assert fast_query_intent("Удали всё расписание Тимура", people, {}) is None

    x = fast_clear_intent("Очисти школьное расписание Нины", people)
    assert x and x.intent == IntentType.CLEAR_SCHEDULE and x.person == "Нина"
    assert x.category == "Школа"

    x = fast_edit_intent("В среду вместо английского будет физкультура", people, {"explicit_context":{"person":"Тимур"}})
    assert x and x.intent == IntentType.EDIT_SCHEDULE_ITEM
    assert x.person == "Тимур"
    assert x.original_reference
    assert x.title

    assert fast_mutation_intent("Удали тренировки BMX до конца недели в 17", people, {}) is None

    p = ExtractedIntent.model_validate({"intent":"create_event","person":["Тимур"]})
    assert p.person == "Тимур"
    p2 = ExtractedIntent.model_validate({"intent":"create_event","person":"['Тимур']"})
    assert p2.person == "Тимур"

    print("V031_TEST_SMOKE=PASS")


if __name__ == "__main__":
    main()
