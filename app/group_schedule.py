"""Source-grounded selection of a named family's group from a multi-group timetable.

No DB writes. Clear source-grounded slots are authoritative; AI may resolve
contextual ambiguity but never acts as a second mandatory examiner of time slots.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from collections import Counter
import re

_DAY_PATTERN = r"понедельник|вторник|среда|четверг|пятница|суббота|воскресенье|воскр|пн|вт|ср|чт|пт|сб|вс"
_DAY = re.compile(r"^\s*(" + _DAY_PATTERN + r")\b\.?\s*(?P<remainder>.*)$", re.I)
_DAYS = {name: day for day, name in enumerate(
    ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"))}
_DAYS.update({"пн": 0, "вт": 1, "ср": 2, "чт": 3, "пт": 4, "сб": 5, "вс": 6, "воскр": 6})
_GROUP = re.compile(
    r"\b(?:младшая|средняя|старшая)(?:\s*[/+,]\s*(?:младшая|средняя|старшая))*\s+групп(?:а|ы)\b"
    r"|\bвсе\s+группы\b", re.I,
)
_GROUP_LABEL = re.compile(r"\b(младшая|средняя|старшая)\b", re.I)
_TIME = re.compile(r"(?<!\d)(\d{1,2})[:.\-](\d{2})\s*(?:[-–—]|до)\s*(\d{1,2})[:.\-](\d{2})(?!\d)", re.I)
# Find interval-like rows that the strict parser cannot safely normalize.
_TIME_CANDIDATE = re.compile(r"(?<!\d)\d{1,2}(?:[:.\-]\d{2})?\s*(?:[-–—]|до)\s*\d{1,2}(?:[:.\-]\d{2})?(?!\d)", re.I)
# A broad clock token catches partial/unsupported lines. Every clock token in a
# schedule row must be accounted for by ONE complete interval or be unresolved.
_CLOCK_TOKEN = re.compile(r"(?<!\d)\d{1,2}[:.]\d{2}(?!\d)")
_DASHES = str.maketrans({'−':'-', '‑':'-', '‒':'-', '‐':'-', '–':'-', '—':'-', '~':'-'})
_COMPACT_RANGE = re.compile(r"(?<!\d)(\d{4})\s*-\s*(\d{4})(?!\d)")


def _normalize_interval_text(value: str) -> str:
    """Normalize common typography and spoken interval syntax for parsing only.

    Provenance/evidence continues to reference original text. Never silently
    fix malformed hours/minutes; those become unresolved later.
    """
    value = value.translate(_DASHES)
    value = re.sub(r'(?i)\bс\s+(?=\d{1,2}[:.]\d{2})', '', value)
    value = re.sub(r'(?i)\s+(?:по|до)\s+(?=\d{1,2}[:.]\d{2})', '-', value)
    def compact(m):
        sh, sm, eh, em = (int(x) for x in (m[1][:2],m[1][2:],m[2][:2],m[2][2:]))
        if sh < 24 and sm < 60 and eh < 24 and em < 60:
            return f'{sh:02d}:{sm:02d}-{eh:02d}:{em:02d}'
        return m.group(0)
    return _COMPACT_RANGE.sub(compact,value)


def _time_candidates(line: str) -> bool:
    return bool(_TIME_CANDIDATE.search(line) or _CLOCK_TOKEN.search(line)
                or _COMPACT_RANGE.search(line))


def _physical_to_logical_lines(text: str):
    """Split only unambiguous multi-group DOCX pipe rows into separate entries.

    The first segment retains weekday; later segments inherit only the weekday,
    never the preceding timed row's group. Ambiguous pipe layouts remain intact
    and are rejected by the multi-interval guard below.
    """
    for number, raw in enumerate((text or '').splitlines(), 1):
        segments=[part.strip() for part in raw.split('|')]
        if (len(segments) > 1 and
            sum(bool(_TIME.search(_normalize_interval_text(x))) for x in segments) >= 2 and
            sum(bool(_GROUP.search(x)) for x in segments) >= 2):
            for segment in segments:
                if segment:
                    yield number, segment
        else:
            yield number, raw

_SPORT = re.compile(r"(?<!\w)(?:bmx|pbmx|бмх|вмх)(?!\w)", re.I)
MAX_GROUP_SOURCE_CHARS = 60000
# Use whole calendar words: “Мартин” and “Маяковского” are not months.
_MONTH = re.compile(
    r"(?i)(?<![а-яёa-z])(?:"
    r"январ(?:ь|я|е|ю)|феврал(?:ь|я|е|ю)|март(?:а|е|у)?|"
    r"апрел(?:ь|я|е|ю)|ма(?:й|я|е|ю|ем)|июн(?:ь|я|е|ю)|"
    r"июл(?:ь|я|е|ю)|август(?:а|е|у)?|сентябр(?:ь|я|е|ю)|"
    r"октябр(?:ь|я|е|ю)|ноябр(?:ь|я|е|ю)|декабр(?:ь|я|е|ю)"
    r")(?![а-яёa-z])"
)
_SEASON = re.compile(
    r"(?i)\b(?:сезон\w*|семестр\w*|четверт\w*|каникул\w*|"
    r"лето|лета|летом|на\s+лето|до\s+конца\s+года|"
    r"до\s+конца\s+четверти)\b"
)
_YEAR_RANGE = re.compile(r"(?<!\d)(?:19|20)\d{2}\s*[-–—/]\s*(?:19|20)\d{2}(?!\d)")
_SHORT_DATE = re.compile(r"(?<!\d)(\d{1,2})\.(\d{1,2})(?:\.(?:\d{2}|\d{4}))?(?!\d)")

_STOP = re.compile(r"\b(?:отмени|удали|замени|перенеси|очисти)\b", re.I)
_REPLACE_REQUEST = re.compile(
    r"(?i)\b(?:замени|заменить|заменой|вместо|обнови|replace)\b"
)


def _looks_like_ddmm_range(match: re.Match[str]) -> bool:
    """Ambiguous dotted DD.MM-DD.MM vs HH.MM-HH.MM: never create a slot.

    Require both parts to be plausible calendar dates. E.g. 01.09-02.09 is
    ambiguous and blocked; 10.30-12.00 cannot be DD.MM (months 30/00) and
    remains a valid clock interval, preserving compatibility.
    """
    if ':' in match.group(0) or match.group(0).count('.') != 2:
        return False
    first_day, first_month, last_day, last_month = (int(x) for x in match.groups())
    return (1 <= first_day <= 31 and 1 <= first_month <= 12 and
            1 <= last_day <= 31 and 1 <= last_month <= 12)


def looks_like_replace_multigroup(text: str, *, hint: str = '') -> bool:
    """Detect explicit unsafe replacement BEFORE ordinary parser fallback.

    The automated multigroup path currently supports add-only previews. Any
    explicit request to replace a multi-group schedule must not fall through
    into ordinary single-owner extraction or be silently changed to add.
    """
    value = text or ''
    normalized = _normalize_interval_text(value)
    schedule_cue = bool(re.search(r'(?i)\b(?:расписан[а-яё]*|timetable|schedule)\b',
                                  value + '\n' + hint))
    return (bool(_REPLACE_REQUEST.search(hint)) and
            len(_GROUP.findall(value)) >= 2 and
            (bool(_TIME.search(normalized)) or _time_candidates(normalized) or schedule_cue))



@dataclass(frozen=True)
class Slot:
    weekday: int
    group: str
    start: str
    end: str
    title: str
    location: str | None
    evidence: str


def has_calendar_bounds(text: str) -> bool:
    """Fail closed for true calendar bounds, never mistake times for dates.

    Caller should pass the group-specific timetable plus shared headers when
    available.  No duration is silently inferred or converted to perpetual.
    """
    source = text or ''
    # A dotted date range can look like a valid clock interval (01.09-02.09).
    # Match on typography-normalized source, but do not normalize years/compact
    # numbers: the raw evidence remains authoritative for calendar boundaries.
    typographic_source = source.translate(_DASHES)
    if any(_looks_like_ddmm_range(m) for m in _TIME.finditer(typographic_source)):
        return True
    # Mask only unambiguous HH:MM-HH:MM / HH.MM-HH.MM clock intervals.
    unmasked = _TIME.sub(lambda m: ' ' * len(m.group(0)), typographic_source)
    if _YEAR_RANGE.search(unmasked) or _SEASON.search(unmasked) or _MONTH.search(unmasked):
        return True
    for m in _SHORT_DATE.finditer(unmasked):
        if not (1 <= int(m.group(1)) <= 31 and 1 <= int(m.group(2)) <= 12):
            continue
        # An isolated 12.05 in a time row is ambiguous, NOT proof of May 12.
        # The independent interval-completeness check rejects lone clocks.
        line_start = unmasked.rfind('\n', 0, m.start()) + 1
        line_end = unmasked.find('\n', m.end())
        if line_end < 0:
            line_end = len(unmasked)
        line = unmasked[line_start:line_end]
        prefix = line[:m.start()-line_start]
        is_dated_header = bool(_DAY.match(line))
        has_date_cue = bool(re.search(r'(?i)\b(?:с|до|от|по|дата|на|период)\s*$',prefix))
        has_year = m.group(0).count('.') == 2
        if is_dated_header or has_date_cue or has_year:
            return True
    return False


def looks_like_multigroup(text: str, *, hint: str = '') -> bool:
    value = _normalize_interval_text(text or "")
    # Partial OCR may omit one time column. Divert it to the safe group
    # workflow rather than the generic batch import of every age group.
    # Group names and the sport alone can be an off-hand comment, not a timetable.
    # A real interval OR an explicit schedule caption is required for routing.
    schedule_hint = bool(re.search(r'(?i)\b(?:расписан[а-яё]*|timetable|schedule)\b', value + '\n' + hint))
    return (not _STOP.search(value) and len(_GROUP.findall(value)) >= 2
            and (bool(_TIME.search(value)) or schedule_hint)
            # Never force an unrelated swimming/music schedule into BMX.
            and bool(_SPORT.search(value + '\n' + hint)))



def looks_like_unclassified_multigroup(text: str, *, hint: str = '') -> bool:
    """Block generic import of a multi-group schedule lacking a safe sport label."""
    value=text or ''
    schedule_hint=bool(re.search(r'(?i)\b(?:расписан[а-яё]*|timetable|schedule)\b', value+'\n'+hint))
    return (not _STOP.search(value) and len(_GROUP.findall(value)) >= 2
            and (bool(_TIME.search(_normalize_interval_text(value))) or schedule_hint)
            and not _SPORT.search(value+'\n'+hint))


def _person_mentions(text: str, people: list[str]) -> list[str]:
    value = text.casefold()
    result: list[str] = []
    for person in people:
        name = person.strip().casefold()
        if not name or name == '@family':
            continue
        forms = {name}
        if name.endswith('а'):
            forms.update({name[:-1] + 'ы', name[:-1] + 'е', name[:-1] + 'у'})
        elif name.endswith('я'):
            forms.update({name[:-1] + 'и', name[:-1] + 'ю'})
        else:
            forms.update({name + 'а', name + 'у', name + 'е', name + 'ом'})
        if any(re.search(r'(?<!\w)' + re.escape(form) + r'(?!\w)', value) for form in forms):
            result.append(person)
    return result


def requested_owner(text: str, people: list[str]) -> tuple[str | None, str | None]:
    """Resolve an explicit named owner and their group; never infer from headings."""
    value = (text or '').casefold()
    people_found = _person_mentions(value, people)
    person = people_found[0] if len(people_found) == 1 else None
    # Match an actual statement of belonging, not a group's timetable heading.
    groups = re.findall(r'\b(?:он|она|реб[её]нок|сын|дочь|занимается|ходит|учится)\b[^\n.]{0,65}?\b(?:в|из)\s+(младшей|средней|старшей|младшую|среднюю|старшую)\s+групп', value)
    if person and not groups:
        # Canonical family names and common declensions; not specific to sample child A.
        stem = re.escape(person.casefold())
        groups = re.findall(r'(?<!\w)' + stem + r'(?:а|у|ы|е|и|ю)?(?!\w)[^\n.]{0,60}?\b(?:в|из)\s+(младшей|средней|старшей|младшую|среднюю|старшую)\s+групп', value)
    if not groups:
        groups = re.findall(r'\b(?:ему|ей|для\s+него|для\s+неё|у\s+него)\b[^\n.]{0,35}?\b(младшая|средняя|старшая)\s+группа', value)
    if not groups and person:
        # E.g. "Тимур — средняя группа" / "Тимур, средняя группа".
        groups = re.findall(r'\b' + re.escape(person.casefold()) + r'(?:а|у)?\b\s*[-—:,]\s*(младшая|средняя|старшая)\s+группа', value)
    normal = {"младшей": "младшая", "средней": "средняя", "старшей": "старшая", "младшую": "младшая", "среднюю": "средняя", "старшую": "старшая"}
    distinct = {normal.get(g, g) for g in groups}
    group = next(iter(distinct)) if len(distinct) == 1 else None
    return person, group


@dataclass(frozen=True)
class SelectionReport:
    slots: list[Slot]
    unresolved: list[str]
    calendar_source: str


def analyze_group_schedule(text: str, group: str) -> SelectionReport:
    """Safe group selection with per-line time accounting.

    All ambiguous, partial or orphan clocks cause unresolved and MUST block the
    entire downstream proposal. Nothing is written by this function.
    """
    if group not in {'младшая', 'средняя', 'старшая'}:
        return SelectionReport([], ['Неизвестная возрастная группа'], '')
    day: int | None = None
    place: str | None = None
    current_groups: set[str] | None = None
    # A group is inherited ONLY from a standalone header without a time.
    pending: int | None = None
    selected: list[Slot] = []
    issues: list[str] = []
    calendar_lines: list[str] = []

    for number, raw in _physical_to_logical_lines(text):
        original=' '.join(raw.split()).strip().lstrip('•-* ')
        if not original:
            continue
        line=_normalize_interval_text(original)
        found_day=_DAY.match(line)
        if found_day:
            calendar_lines.append(original)
            pending=None
            current_groups=None
            day=_DAYS[found_day.group(1).casefold()]
            remainder=found_day.group('remainder').strip(' :–—-,|')
            inline_group=_GROUP.search(remainder)
            if inline_group:
                prefix=remainder[:inline_group.start()]
                prefix_time=_TIME.search(prefix)
                # Location BEFORE time must survive: "Вс Спортивный комплекс 10:00-12:00 Все группы".
                if prefix_time:
                    place=prefix[:prefix_time.start()].strip(' :–—-,|()') or None
                    line=remainder
                elif _time_candidates(prefix):
                    # Incomplete time in prefix must not be consumed as location.
                    place=None
                    line=remainder
                else:
                    place=prefix.strip(' :–—-,|()') or None
                    line=remainder[inline_group.start():]
            elif _time_candidates(remainder):
                # A time without an age group is ambiguous; retain it for an issue.
                first_clock=_CLOCK_TOKEN.search(remainder)
                place=(remainder[:first_clock.start()].strip(' :–—-,|()')
                       if first_clock else '') or None
                line=remainder
            else:
                place=remainder.strip(' :–—-,|()') or None
                continue

        match_group=_GROUP.search(line)
        if match_group:
            if re.search(r'(?i)\bвсе\s+группы\b',match_group.group(0)):
                current_groups={'все'}
            else:
                current_groups={x.casefold() for x in _GROUP_LABEL.findall(match_group.group(0))}
            pending=None

        found_intervals=list(_TIME.finditer(line))
        has_time=_time_candidates(line)
        if len(found_intervals) != 1 and has_time:
            issue='несколько интервалов в одной строке' if len(found_intervals)>1 else 'не удалось разобрать интервал'
            issues.append(f'Строка {number}: {issue} — {original[:140]}')
            current_groups=None
            pending=None
            continue
        if len(found_intervals)==1:
            found_time=found_intervals[0]
            if _looks_like_ddmm_range(found_time):
                issues.append(f'Строка {number}: похоже на диапазон дат, не время — {original[:140]}')
                current_groups=None
                pending=None
                calendar_lines.append(original)
                continue
            # Clocks outside the ONE parsed range indicate unaccounted timetable data.
            leftovers=line[:found_time.start()]+' '+line[found_time.end():]
            if _time_candidates(leftovers):
                issues.append(f'Строка {number}: дополнительное/неполное время — {original[:140]}')
                current_groups=None
                pending=None
                continue
            reason=None
            if day is None:
                reason='не указан день'
            elif not current_groups:
                reason='не указана группа'
            sh,sm,eh,em=(int(x) for x in found_time.groups())
            if sh>23 or eh>23 or sm>59 or em>59 or (sh,sm)>=(eh,em):
                reason='недопустимое время'
            if reason:
                issues.append(f'Строка {number}: {reason} — {original[:140]}')
                current_groups=None
                pending=None
                continue
            # Set group to None after every timed row, even when it belongs to
            # another group. Never inherit a timed row's age group.
            selected_groups=current_groups
            current_groups=None
            if group not in selected_groups and 'все' not in selected_groups:
                pending=None
                continue
            start,end=f'{sh:02d}:{sm:02d}',f'{eh:02d}:{em:02d}'
            rest=line[found_time.end():]
            rest=_GROUP.sub('',rest).strip(' .;–—-|:,')
            chosen_group=group if group in selected_groups else 'все'
            selected.append(Slot(day,chosen_group,start,end,rest,place,original))
            pending=len(selected)-1
            calendar_lines.append(original)
            continue
        if match_group is not None:
            if group in current_groups or 'все' in current_groups:
                calendar_lines.append(original)
            continue
        if pending is not None:
            if _SPORT.search(line) or 'ОФП' in line.upper():
                prev=selected[pending]
                supplement=line.strip(' .;-–—|')[:90]
                if not prev.title:
                    new_title=supplement
                elif supplement.casefold() not in prev.title.casefold():
                    new_title=prev.title+('+' if supplement == 'ОФП' else ' ')+supplement
                else:
                    new_title=prev.title
                selected[pending]=replace(prev,title=new_title[:90],evidence=prev.evidence+'\n'+original)
            pending=None
        if has_calendar_bounds(original):
            calendar_lines.append(original)

    distinct: dict[tuple[int,str,str],Slot]={}
    for slot in selected:
        slot=replace(slot,title=slot.title or 'BMX')
        key=(slot.weekday,slot.start,slot.end)
        previous=distinct.get(key)
        if previous is None or (previous.group == 'все' and slot.group == group):
            distinct[key]=slot
    return SelectionReport(list(distinct.values()),issues,'\n'.join(calendar_lines))

def group_calendar_bound_issues(text: str, target_group: str) -> list[str]:
    """Find season/date limits with the scope of the group's *original* source.

    Headers shared by all groups and ambiguously scoped limits are blockers.
    Explicitly foreign-group limits must not turn a valid selected schedule
    into an indefinite-period error. We reject rather than guess the duration.
    """
    issues: list[str] = []
    scope: set[str] | None = None  # None = shared or undetermined
    for number, raw in _physical_to_logical_lines(text):
        line = ' '.join(raw.split()).strip().lstrip('•-* ')
        if not line:
            continue
        day_match = _DAY.match(line)
        rest = day_match.group('remainder').strip(' :–—-,|') if day_match else line
        # A day header starts a fresh timetable segment unless it also names
        # a group. A group-only header remains active until another header.
        if day_match:
            scope = None
        groups = _GROUP.search(rest)
        if groups:
            marker = groups.group(0)
            if re.search(r'(?i)\bвсе\s+группы\b', marker):
                scope = None
            else:
                scope = {s.casefold() for s in _GROUP_LABEL.findall(marker)}
        if not has_calendar_bounds(line):
            continue
        if scope is not None and target_group not in scope:
            # Only a demonstrably foreign group's line can be skipped.
            continue
        issues.append(f'Строка {number}: уточните период действия — {line[:120]}')
    return issues


def grounded_records_from_slots(slots: list[Slot], person: str, group: str):
    """Construct all mutable calendar fields solely from the validated source.

    The caller has already resolved the person/group and rejected any unresolved
    lines or unbounded season markers. This function never calls a model.
    """
    from .models import BatchExtraction, ImportedRecord
    records = [ImportedRecord(
        kind='recurring', person=person, category='BMX',
        title=slot.title or 'BMX', weekday=slot.weekday,
        start_time=slot.start, end_time=slot.end,
        location=slot.location, source_evidence=slot.evidence[:240],
        notes=f'Группа: {group}', provenance='source_grounded',
    ) for slot in slots]
    return BatchExtraction(
        document_type='BMX weekly training',
        provenance='source_grounded', inferred_person=person,
        records=records,
        summary=f'Расписание {person}, группа {group}, {len(records)} занятий',
    )


def select_slots(text: str, group: str) -> list[Slot]:
    """Compatibility selector; ONLY analyze_group_schedule exposes missing rows.

    Do not use select_slots alone to authorize a write/preview.
    """
    return analyze_group_schedule(text,group).slots


def _clock(value) -> str | None:
    if value is None:
        return None
    m = re.fullmatch(r'\s*(\d{1,2}):(\d{2})(?::00)?\s*', str(value))
    if m and 0 <= int(m.group(1)) <= 23 and 0 <= int(m.group(2)) <= 59:
        return f'{int(m.group(1)):02d}:{int(m.group(2)):02d}'
    return None


def ai_record_key(row) -> tuple[int, str, str] | None:
    days = [row.weekday] if getattr(row, 'weekday', None) is not None else getattr(row, 'weekdays', [])
    if getattr(row, 'kind', None) != 'recurring' or len(days) != 1 or not isinstance(days[0], int) or not 0 <= days[0] <= 6:
        return None
    start, end = _clock(getattr(row, 'start_time', None)), _clock(getattr(row, 'end_time', None))
    if start is None or end is None or start >= end:
        return None
    return days[0], start, end


def ai_source_text(slots: list[Slot]) -> str:
    names = list(_DAYS)
    return '\n'.join(
        f'{names[s.weekday]}{(" ("+s.location+")") if s.location else ""}: '
        f'{"все группы" if s.group == "все" else s.group + " группа"} {s.start}-{s.end} {s.title}; '
        f'ИСТОЧНИК: {s.evidence}' for s in slots
    )


def verify_ai_records(slots: list[Slot], records: list) -> bool:
    """Compare normalized multisets; reject malformed AI rows before Counter()."""
    if not slots or not records:
        return False
    expected = [(s.weekday, s.start, s.end) for s in slots]
    actual = [ai_record_key(row) for row in records]
    return None not in actual and Counter(expected) == Counter(actual)
