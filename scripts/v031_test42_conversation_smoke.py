from __future__ import annotations

from datetime import date

from app.intent_router import fast_single_event_intent
from app.models import IntentType


def main() -> None:
    people = ["Тимур", "Нина", "Серёжа", "Оля", "Семья"]

    x = fast_single_event_intent("завтра BMX в 17", people, {})
    assert x and x.intent == IntentType.CREATE_EVENT
    assert x.category == "BMX"
    assert x.title == "BMX"
    assert x.date_expression == "завтра"
    assert x.start_time == "17:00"

    x = fast_single_event_intent("у Тимура завтра математика в 10", people, {})
    assert x and x.intent == IntentType.CREATE_EVENT
    assert x.person == "Тимур"
    assert x.category == "Школа"
    assert x.title.casefold() == "математика"
    assert x.start_time == "10:00"

    x = fast_single_event_intent("Нине в пятницу стоматолог в 16:30", people, {})
    assert x and x.person == "Нина"
    assert x.category == "Врач"
    assert x.title.casefold() == "стоматолог"
    assert x.start_time == "16:30"

    # Questions must not mutate.
    assert fast_single_event_intent("когда завтра BMX?", people, {}) is None
    # Recurring phrase stays with the recurring router.
    assert fast_single_event_intent("каждую среду английский в 18", people, {}) is None

    print("V031_TEST42_CONVERSATION_SMOKE=PASS")


if __name__ == "__main__":
    main()
