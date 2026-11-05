"""Conservative, source-grounded extraction of explicit weekly timetables.

This module does not access storage and never writes a calendar entry.  Its
scope is deliberately narrow: named household members, visible weekdays, and
complete HH:MM–HH:MM intervals.  Other utterances remain with the AI planner.
"""
from __future__ import annotations

import re
from .models import ExtractedIntent, IntentType, MessagePlan

_DAYS = {
    0: r"понедельник(?:ам|а|е)?|пн",
    1: r"вторник(?:ам|а|е)?|вт",
    2: r"сред(?:а|у|е|ам)|ср",
    3: r"четверг(?:ам|а|е)?|чт",
    4: r"пятниц(?:а|у|е|ам)|пт",
    5: r"суббот(?:а|у|е|ам)|сб",
    6: r"воскресень(?:е|я|ю|ям)|вс",
}
_DAY_RE = re.compile(r"(?<!\w)(?:" + "|".join(f"(?P<d{day}>{pattern})" for day, pattern in _DAYS.items()) + r")(?!\w)", re.I)
_RANGE_RE = re.compile(r"(?<!\d)(?P<sh>\d{1,2})[:.](?P<sm>[0-5]\d)\s*[-–—]\s*(?P<eh>\d{1,2})[:.](?P<em>[0-5]\d)(?!\d)")
_SUBJECTS = (
    (r"\bанглийск\w*", "Английский"),
    (r"\b(?:bmx|бмх)\b", "BMX"),
    (r"\bтанц\w*", "Танцы"),
    (r"\bплаван\w*", "Плавание"),
    (r"\bмузык\w*", "Музыка"),
    (r"\bфутбол\w*", "Футбол"),
)


def source_intervals(text: str) -> set[tuple[str, str]]:
    """Return explicit valid time pairs as canonical HH:MM values."""
    result: set[tuple[str, str]] = set()
    for match in _RANGE_RE.finditer(text):
        h1, h2 = int(match['sh']), int(match['eh'])
        if h1 > 23 or h2 > 23:
            continue
        start = f"{h1:02d}:{match['sm']}"
        end = f"{h2:02d}:{match['em']}"
        if (h1, int(match['sm'])) >= (h2, int(match['em'])):
            continue
        result.add((start, end))
    return result


def reconstruct_weekly_schedule(text: str, people: list[str]) -> MessagePlan | None:
    """Build a plan only if *all* time ranges have clear owner, day and subject.

    One template may cover multiple weekdays only when its start AND end times
    are identical.  Differing times always produce separate actions.
    """
    raw = (text or "")[:5000]
    if re.search(r"\b(отмен[аиы]|удал[иь]|перенес[иём]|перенести|не\s+будет|очист[иь]|замени|измен[иь])\b", raw, re.I):
        return None
    ranges = list(_RANGE_RE.finditer(raw))
    if len(ranges) < 2 or len(ranges) > 12:
        return None
    names: list[tuple[int, int, str]] = []
    for person in people:
        if not person or person == "@family":
            continue
        for mention in re.finditer(r"(?<!\w)" + re.escape(person) + r"(?!\w)", raw, re.I):
            names.append((mention.start(), mention.end(), person))
    names.sort()
    if not names:
        return None
    subjects = [name for regex, name in _SUBJECTS if re.search(regex, raw, re.I)]
    if len(subjects) != 1:
        return None
    title = subjects[0]
    teacher = None
    if title == "Английский":
        teacher_match = re.search(r"английск\w*\s*\(([^\n()]{1,50})\)", raw, re.I)
        if teacher_match:
            teacher = teacher_match.group(1).strip()

    result: list[ExtractedIntent] = []
    previous_end = 0
    for match in ranges:
        sh, eh = int(match['sh']), int(match['eh'])
        if sh > 23 or eh > 23 or (sh, int(match['sm'])) >= (eh, int(match['em'])):
            return None
        candidates = [entry for entry in names if entry[0] < match.start()]
        if not candidates:
            return None
        current_clause_names = {entry[2] for entry in names
                                if previous_end <= entry[0] < match.start()}
        if len(current_clause_names) > 1:
            # "Тимур и Нина в понедельник" does not authorise choosing just
            # the last name (or silently duplicating records for both).
            return None
        owner = candidates[-1][2]
        # A weekday describes only the following time range; never carry a
        # weekday over an earlier range or reuse a different time by accident.
        within = raw[max(previous_end, candidates[-1][1]):match.start()]
        days = sorted({day for found in _DAY_RE.finditer(within)
                       for day in range(7) if found.group(f'd{day}') is not None})
        if not days:
            return None
        result.append(ExtractedIntent(
            intent=IntentType.CREATE_RECURRING,
            person=owner,
            category=title,
            title=title,
            start_time=f"{sh:02d}:{match['sm']}",
            end_time=f"{eh:02d}:{match['em']}",
            weekdays=days,
            notes=f"Преподаватель: {teacher}" if teacher else None,
            source_evidence=raw[max(previous_end, candidates[-1][1]):match.end()].strip()[:240],
        ))
        previous_end = match.end()
    return MessagePlan(actions=result) if result else None


def missing_source_intervals(text: str, plan: MessagePlan | None) -> set[tuple[str, str]]:
    """Prevent dropping a visible time slot in a model-created weekly plan."""
    visible = source_intervals(text)
    if not plan or not visible or not plan.actions:
        return set()
    if not all(action.intent == IntentType.CREATE_RECURRING for action in plan.actions):
        return set()
    represented = {(a.start_time, a.end_time) for a in plan.actions}
    return visible - represented
