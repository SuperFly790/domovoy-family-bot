from __future__ import annotations

import re
from typing import Any

from .duty_safety import fold, named_people

from .models import ExtractedIntent, IntentType
from .categories import DEFAULT_CATEGORIES
from .periods import parse_period_range
from .duty_safety import is_duty_text, time_pairs


def _name_forms(name: str) -> set[str]:
    n = name.casefold().strip()
    forms = {n}
    if n.endswith("а") and len(n) > 2:
        stem = n[:-1]
        forms.update({stem + "ы", stem + "и", stem + "у", stem + "е", stem + "ой"})
    elif n.endswith("я") and len(n) > 2:
        stem = n[:-1]
        forms.update({stem + "и", stem + "ю", stem + "е", stem + "ей"})
    elif n.endswith('й') and len(n)>2:
        stem = n[:-1]
        forms.update({stem+'я',stem+'ю',stem+'ем',stem+'е'})
    elif n[-1:].isalpha():
        forms.update({n + "а", n + "у", n + "ом", n + "е"})
    return forms


def _find_person(text: str, people: list[str]) -> str | None:
    folded = fold(text)
    matches = set()
    for p in sorted(people, key=len, reverse=True):
        if any(re.search(rf"(?<![а-яёa-z0-9]){re.escape(fold(form))}(?![а-яёa-z0-9])", folded) for form in _name_forms(p)):
            matches.add(p)
    return next(iter(matches)) if len(matches) == 1 else None


def find_person_in_text(text: str, people: list[str]) -> str | None:
    return _find_person(text, people)


def fast_query_intent(text: str, people: list[str], state: dict[str, Any] | None = None) -> ExtractedIntent | None:
    """Deterministic routing for common read-only questions.

    This intentionally handles only high-confidence read queries. Anything that may mutate data
    or is semantically complex falls through to the local LLM.
    """
    clean = " ".join(text.casefold().strip().split())
    if not clean:
        return None

    # This is a read-only phrase, not an edit command. It must be checked
    # before the destructive/edit guard below.
    if re.search(r"\b(что\s+изменилось|какие\s+изменения|изменения)\b", clean):
        person = _find_person(text, people)
        return ExtractedIntent(intent=IntentType.QUERY_CHANGES, person=person)

    # Destructive/edit commands must never be hijacked by read-only "расписание".
    if re.search(r"\b(удал\w*|очист\w*|сотр\w*|убер\w*|замен\w*|измени(?!лось)\w*|вместо)\b", clean):
        return None
    state = state or {}
    explicit = state.get("explicit_context") or {}
    context_person = explicit.get("person") or state.get("last_person")
    person = _find_person(text, people)

    if ("каникул" in clean or "отпускные периоды" in clean) and re.search(r"\b(когда|следующ|ближайш)", clean):
        return ExtractedIntent(intent=IntentType.QUERY_HOLIDAYS, person=person)

    date_expr = None
    for token in ["послезавтра", "позавчера", "сегодня", "завтра", "вчера"]:
        if token in clean:
            date_expr = token
            break

    # Follow-up: «А у другого человека?» after an agenda/week/history question.
    if clean.startswith("а у ") and person and state.get("last_topic") in {"agenda", "week", "history"}:
        topic = state.get("last_topic")
        intent = IntentType.QUERY_WEEK if topic == "week" else IntentType.QUERY_AGENDA
        return ExtractedIntent(intent=intent, person=person, date_expression=state.get("last_date_context"))

    # Follow-up: «А послезавтра?» keeps person/topic.
    if clean.startswith("а ") and date_expr and state.get("last_topic") in {"agenda", "week", "history"}:
        topic = state.get("last_topic")
        intent = IntentType.QUERY_WEEK if topic == "week" else IntentType.QUERY_AGENDA
        return ExtractedIntent(intent=intent, person=context_person, date_expression=date_expr)

    if is_duty_text(clean) and re.search(r"\b(недел[яюе]|на неделе|на неделю|эту неделю)\b", clean) and re.search(r"\b(что|какие|когда|расписание|план|дежурств)\w*", clean):
        return ExtractedIntent(intent=IntentType.QUERY_WEEK, person=person or context_person,
                               category='Дежурство', date_expression='сегодня')

    if is_duty_text(clean) and re.search(r"\b(что|какие|когда|покажи)\b", clean):
        return ExtractedIntent(intent=IntentType.QUERY_AGENDA, person=person or context_person,
                               category='Дежурство', date_expression=date_expr or text)

    if re.search(r"\b(что|какие|расписание|уроки|занятия|дела|план)\b", clean) and (
        date_expr or person or re.search(r"\b(понедельник|вторник|сред|четверг|пятниц|суббот|воскресен)\b", clean)
    ):
        # Let the deterministic date resolver parse weekday words from this original phrase.
        return ExtractedIntent(intent=IntentType.QUERY_AGENDA, person=person or context_person, date_expression=date_expr or text)

    if re.search(r"\b(недел[яюе]|на неделю|эта неделя)\b", clean) and re.search(r"\b(что|расписание|план|занятия)\b", clean):
        return ExtractedIntent(intent=IntentType.QUERY_WEEK, person=person or context_person, date_expression=date_expr)

    if re.search(r"\b(когда|следующ|ближайш)\b", clean) and not re.search(r"\b(добав|перенес|отмен|запиши|создай)\b", clean):
        # Category/title extraction is intentionally left broad; LLM can handle complex versions.
        words = re.sub(r"[^a-zа-яё0-9 ]", " ", clean).split()
        stop = {"когда", "следующий", "следующая", "следующее", "следующие", "ближайший", "ближайшая", "у", "будет"}
        if person:
            stop.update(_name_forms(person))
        category = " ".join(w for w in words if w not in stop) or None
        return ExtractedIntent(intent=IntentType.QUERY_NEXT_ACTIVITY, person=person or context_person, category=category)

    return None

WEEKDAY_WORDS = {
    0: ("понедельник", "понедельникам", "пн"),
    1: ("вторник", "вторникам", "вт"),
    2: ("среда", "среду", "средам", "ср"),
    3: ("четверг", "четвергам", "чт"),
    4: ("пятница", "пятницу", "пятницам", "пт"),
    5: ("суббота", "субботу", "субботам", "сб"),
    6: ("воскресенье", "воскресеньям", "вс"),
}


def _extract_time(clean: str) -> str | None:
    # "в 17", "в 17:30", "на 17.30"
    m = re.search(r"(?:\bв\b|\bна\b|\bк\b)\s*(\d{1,2})(?:[:.](\d{2}))?(?!\d)", clean)
    if not m:
        m = re.search(r"(?<!\d)(\d{1,2})[:.](\d{2})(?!\d)", clean)
    if not m:
        return None
    hour = int(m.group(1))
    minute = int(m.group(2) or 0)
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return f"{hour:02d}:{minute:02d}"
    return None


def _extract_weekdays(clean: str) -> list[int]:
    days: list[int] = []
    for idx, forms in WEEKDAY_WORDS.items():
        for form in forms:
            if re.search(rf"(?<![а-яёa-z0-9]){re.escape(form)}(?![а-яёa-z0-9])", clean):
                days.append(idx)
                break
    return sorted(set(days))


def _matched_category_alias(clean: str) -> tuple[str | None, str | None, str | None]:
    """Return (key, display, matched_alias) using the whole category registry."""
    hits: list[tuple[int, str, str, str]] = []
    for key, (display, aliases) in DEFAULT_CATEGORIES.items():
        if key == "other":
            continue
        for alias in [display, *aliases]:
            folded = alias.casefold().strip()
            if len(folded) < 2:
                continue
            if re.search(rf"(?<![а-яёa-z0-9]){re.escape(folded)}(?![а-яёa-z0-9])", clean):
                hits.append((len(folded), key, display, alias))
    if not hits:
        return None, None, None
    hits.sort(reverse=True)
    _, key, display, alias = hits[0]
    return key, display, alias


def _category_from_text(clean: str) -> tuple[str | None, str | None]:
    key, display, alias = _matched_category_alias(clean)
    if key:
        # Preserve a useful school-subject title instead of generic "Школа".
        if key == "school" and alias and alias.casefold() not in {"школа", "урок", "уроки"}:
            return display, alias[:1].upper() + alias[1:]
        if key == "medical" and alias and alias.casefold() not in {"врач", "доктор"}:
            return display, alias[:1].upper() + alias[1:]
        return display, display

    if is_duty_text(clean):
        return "Дежурство", "Дежурство"
    if re.search(r"\bотпуск\w*\b", clean):
        return "Отпуск", "Отпуск"
    if re.search(r"\bканикул\w*\b", clean):
        return "Каникулы", "Каникулы"
    if re.search(r"\b(bmx|бмх)\b|велотрениров", clean):
        return "BMX", "BMX"
    if "английск" in clean or re.search(r"\benglish\b", clean):
        return "Английский", "Английский"
    if "танц" in clean or "хореограф" in clean:
        return "Танцы", "Танцы"
    if "стоматолог" in clean:
        return "Врач", "Стоматолог"
    if re.search(r"\bврач\b|поликлиник", clean):
        return "Врач", "Врач"
    if "урок" in clean or "школ" in clean:
        return "Школа", "Школа"
    if "трениров" in clean:
        return "Спорт", "Тренировка"
    return None, None


def _extract_single_date_expression(text: str) -> str | None:
    clean = " ".join(text.casefold().strip().split())
    for token in ("послезавтра", "сегодня", "завтра"):
        if re.search(rf"(?<![а-яёa-z0-9]){token}(?![а-яёa-z0-9])", clean):
            return token

    for _, forms in WEEKDAY_WORDS.items():
        for form in forms:
            if re.search(rf"(?<![а-яёa-z0-9]){re.escape(form)}(?![а-яёa-z0-9])", clean):
                return form

    m = re.search(r"\b\d{1,2}[./]\d{1,2}(?:[./]\d{2,4})?\b", clean)
    if m:
        return m.group(0)

    months = (
        "января|февраля|марта|апреля|мая|июня|июля|августа|"
        "сентября|октября|ноября|декабря"
    )
    m = re.search(rf"\b\d{{1,2}}\s+(?:{months})(?:\s+\d{{4}})?\b", clean)
    if m:
        return m.group(0)
    return None


def fast_single_event_intent(
    text: str,
    people: list[str],
    state: dict[str, Any] | None = None,
) -> ExtractedIntent | None:
    """Conversational one-off add without requiring a command verb.

    Examples:
      "завтра BMX в 17"
      "у выбранного человека завтра математика в 10"
      "Нине в пятницу стоматолог в 16"
      "добавь танцы Нине завтра"
    """
    clean = " ".join(text.casefold().strip().split())
    if not clean or "?" in clean:
        return None

    # Read/edit/delete phrases must be handled by other routers.
    if re.search(
        r"\b(что|когда|какие|покажи|расписание\s+на|"
        r"удал\w*|очист\w*|сотр\w*|убер\w*|отмен\w*|"
        r"перенес\w*|перенеси|измени\w*|поменяй|вместо|замен\w*)\b",
        clean,
    ):
        return None

    # Recurring/period language belongs to dedicated routers.
    if re.search(
        r"\b(кажд\w*|по\s+(?:пон|втор|сред|четвер|пят|суб|воскрес|будн)|"
        r"всю\s+недел|до\s+конца\s+(?:недел|месяц)|каникул|отпуск)\w*",
        clean,
    ):
        return None

    category, title = _category_from_text(clean)
    if not category:
        # Unknown activities are intentionally left to the LLM rather than
        # inventing a category/title here.
        return None

    date_expr = _extract_single_date_expression(text)
    mutation_verb = bool(
        re.search(r"\b(добав|запиш|постав|созда|внес|назнач|будет)\w*", clean)
    )
    # Without a verb, require an actual calendar cue. This prevents ordinary
    # statements such as "BMX нравится" from becoming events.
    if not mutation_verb and not date_expr:
        return None

    state = state or {}
    explicit = state.get("explicit_context") or {}
    person = _find_person(text, people) or explicit.get("person")
    if category == 'Дежурство' and not person:
        named = named_people(text, people)
        person = next(iter(named)) if len(named)==1 else None

    duty_times = time_pairs(text) if category == "Дежурство" else []
    return ExtractedIntent(
        intent=IntentType.CREATE_EVENT,
        person=person,
        category=category,
        title=title or category,
        date_expression=date_expr,
        start_time=duty_times[0] if duty_times else _extract_time(clean),
        end_time=duty_times[1] if len(duty_times)==2 else None,
    )



def fast_period_intent(text: str, people: list[str], state: dict[str, Any] | None = None) -> ExtractedIntent | None:
    """High-confidence bounded vacation/school-holiday creation.

    Only handles phrases whose complete date range can be resolved
    deterministically. Ambiguous free text falls through to the normal path.
    """
    clean = " ".join(text.casefold().strip().split())
    if not clean or "?" in clean:
        return None
    if re.search(r"\b(удал\w*|очист\w*|сотр\w*|убер\w*|отмени|покажи|когда)\b", clean):
        return None

    if "отпуск" in clean:
        category, title = "Отпуск", "Отпуск"
    elif "каникул" in clean:
        category, title = "Каникулы", "Каникулы"
    else:
        return None

    period = parse_period_range(text)
    if not period:
        return None
    start_iso, end_iso = period
    state = state or {}
    explicit = state.get("explicit_context") or {}
    person = _find_person(text, people) or explicit.get("person")

    # "у детей" is intentionally left without a single person; main.py turns
    # this into an atomic all children batch.
    return ExtractedIntent(
        intent=IntentType.CREATE_EVENT,
        person=person,
        category=category,
        title=title,
        date_expression=start_iso,
        end_date_expression=end_iso,
    )

def fast_mutation_intent(text: str, people: list[str], state: dict[str, Any] | None = None) -> ExtractedIntent | None:
    """High-confidence conversational creation of finite recurring schedules.

    This covers phrases people naturally use instead of forcing command syntax,
    e.g. «тренировки BMX всю неделю в 17» or
    «добавь BMX по средам и пятницам в 17:00 до конца недели».
    Everything else still falls through to the LLM.
    """
    clean = " ".join(text.casefold().strip().split())
    if not clean or "?" in clean:
        return None
    if re.search(r"\b(удал\w*|очист\w*|сотр\w*|убер\w*|отмени\s+все|замен\w*|измени\w*|вместо)\b", clean):
        return None
    state = state or {}
    explicit = state.get("explicit_context") or {}

    mutation_verb = bool(re.search(r"\b(добав|запиш|постав|созда|внес|назнач|сделай|будет|теперь)\w*", clean))
    schedule_scope = bool(re.search(
        r"всю(?:\s+следующ\w*)?\s+недел|до\s+конца\s+(?:недел|месяц)|следующ\w*\s+недел|"
        r"кажд(?:ый|ую)\s+день|по\s+(?:будн|рабоч|пон|втор|сред|четвер|пят|суб|воскрес)",
        clean,
    ))
    activity_hint = bool(re.search(r"\b(bmx|бмх|трениров|английск|танц|врач|стоматолог|урок|школ)\w*", clean))
    start_time = _extract_time(clean)
    if not ((mutation_verb and (schedule_scope or activity_hint)) or (schedule_scope and activity_hint and start_time)):
        return None

    weekdays = _extract_weekdays(clean)
    valid_until: str | None = None
    date_expr: str | None = None

    every_day = bool(re.search(r"всю(?:\s+следующ\w*)?\s+недел|кажд(?:ый|ую)\s+день", clean))
    all_this_week = bool(re.search(r"всю\s+недел", clean))
    weekdays_only = bool(re.search(r"по\s+(?:будн\w*|рабоч\w*)", clean))
    through_week = bool(re.search(r"до\s+конца\s+недел", clean))
    through_month = bool(re.search(r"до\s+конца\s+месяц", clean))
    next_week = bool(re.search(r"(?:на\s+)?следующ\w*\s+недел", clean))

    if weekdays_only and not weekdays:
        weekdays = [0, 1, 2, 3, 4]

    if next_week:
        # Range is deterministic: Monday..Sunday of the next calendar week.
        date_expr = "следующий понедельник"
        valid_until = "следующее воскресенье"
        if every_day and not weekdays:
            weekdays = list(range(7))
    elif all_this_week or through_week:
        date_expr = "сегодня"
        valid_until = "до конца недели"
        if every_day or not weekdays:
            weekdays = list(range(7))
    elif through_month:
        date_expr = "сегодня"
        valid_until = "до конца месяца"
        if every_day and not weekdays:
            weekdays = list(range(7))
    elif every_day and not weekdays:
        # "каждый день" without a finite horizon is still a valid recurring
        # schedule, but the user will see it in preview before confirmation.
        weekdays = list(range(7))

    if not weekdays:
        return None

    category, title = _category_from_text(clean)
    person = _find_person(text, people) or explicit.get("person")
    return ExtractedIntent(
        intent=IntentType.CREATE_RECURRING,
        person=person,
        category=category,
        title=title or category or "Занятие",
        date_expression=date_expr,
        valid_until_expression=valid_until,
        start_time=start_time,
        weekdays=weekdays,
    )



def fast_clear_intent(text: str, people: list[str]) -> ExtractedIntent | None:
    clean = " ".join(text.casefold().strip().split())
    if not re.search(r"\b(удал\w*|очист\w*|сотр\w*|убер\w*|отмени\s+все)\b", clean):
        return None
    if not re.search(r"\b(расписан\w*|урок\w*|заняти\w*|трениров\w*|bmx|бмх|англий\w*|танц\w*|каникул\w*|отпуск\w*)\b", clean):
        return None
    # Destructive scope must be explicit. A category name alone is not a
    # request to erase a person's future schedule.
    broad_scope = bool(re.search(
        r"\b(?:вс[её]\s+(?:заняти\w*|трениров\w*|урок\w*|расписан\w*)|"
        r"вс[её]\s+расписан\w*|вс[её]\s+(?:каникул\w*|отпуск\w*)|расписан\w*\s+полностью|"
        r"очист\w*\s+(?:вс[её]\s+)?(?:школьн\w*\s+)?расписан\w*|"
        r"удал\w*\s+расписан\w*\s+(?:полностью|целиком))\b", clean))
    has_single_date = bool(re.search(
        r"(?:\b(?:сегодня|завтра|послезавтра|понедельник\w*|вторник\w*|"
        r"сред(?:а|у|ы)|четверг\w*|пятниц\w*|суббот\w*|воскресень\w*)\b|"
        r"\b\d{1,2}[./]\d{1,2}(?:[./]\d{2,4})?\b)", clean))
    if not broad_scope or (has_single_date and not re.search(r"\b(?:начиная\s+с|\bс\s+\d|с\s+субботы|до\s+конца)\b", clean)):
        return None
    person = _find_person(text, people)
    category, title = _category_from_text(clean)
    end_expr = None
    if re.search(r"до\s+конца\s+недел", clean):
        end_expr = "до конца недели"
    elif re.search(r"до\s+конца\s+месяц", clean):
        end_expr = "до конца месяца"
    return ExtractedIntent(
        intent=IntentType.CLEAR_SCHEDULE,
        person=person,
        category=category,
        title=title,
        date_expression="сегодня",
        end_date_expression=end_expr,
    )


def fast_edit_intent(text: str, people: list[str], state: dict[str, Any] | None = None) -> ExtractedIntent | None:
    clean = " ".join(text.casefold().strip().split())
    state = state or {}
    explicit = state.get("explicit_context") or {}
    person = _find_person(text, people) or explicit.get("person")

    # "В среду вместо английского будет физкультура"
    m = re.search(r"вместо\s+(.+?)\s+(?:будет|поставь|сделай)\s+(.+?)(?:\s+в\s+\d{1,2}(?::\d{2})?)?$", clean)
    if m:
        old_title = m.group(1).strip(" ,.")
        new_title = m.group(2).strip(" ,.")
        date_expr = None
        for word in ["сегодня","завтра","послезавтра","понедельник","вторник","среда","среду","четверг","пятница","пятницу","суббота","субботу","воскресенье"]:
            if word in clean:
                date_expr = word
                break
        cat, _ = _category_from_text(new_title)
        return ExtractedIntent(
            intent=IntentType.EDIT_SCHEDULE_ITEM,
            person=person,
            category=cat or "Школа",
            title=new_title[:120],
            original_reference=old_title[:120],
            date_expression=date_expr,
            start_time=_extract_time(clean),
            edit_scope="occurrence",
        )

    # "Измени место английского завтра на кабинет 315"
    m = re.search(
        r"(?:измени|поменяй)\s+место\s+(.+?)"
        r"(?:\s+(сегодня|завтра|послезавтра|в\s+понедельник|во\s+вторник|в\s+среду|в\s+четверг|в\s+пятницу|в\s+субботу|в\s+воскресенье))?"
        r"\s+(?:на|в)\s+(.+)$",
        clean,
    )
    if m:
        old_title = m.group(1).strip(" ,.")
        date_word = (m.group(2) or "").strip()
        location = m.group(3).strip(" ,.")
        date_expr = date_word or None
        return ExtractedIntent(
            intent=IntentType.EDIT_SCHEDULE_ITEM,
            person=person,
            category=None,
            title=None,
            original_reference=old_title[:120],
            date_expression=date_expr,
            location=location[:120],
            edit_scope="occurrence",
        )
    return None

