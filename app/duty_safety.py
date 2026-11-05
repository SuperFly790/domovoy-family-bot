"""Fail-closed safeguards for same-day shifts in Domovoy 0.8.10.

Overnight shifts are deliberately unsupported until a consistent end-date model,
calendar rendering, manual editing, import and rollback tests are implemented.
No DB or API dependency: the original message remains the source of truth.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

DUTY_WORD = re.compile(r"(?<![а-яa-z])дежур(?:ств[а-я]*|н[а-я]*|и(?:т|л[аио]?|м|шь|те|л[а]?|шь)?|я(?:т|л)?|ю)(?![а-яa-z])", re.I)
CLOCK = re.compile(r"(?<![0-9])([01]?\d|2[0-3]):([0-5]\d)(?![0-9])")
OVERNIGHT = re.compile(r"следующ(?:его|ий|ую)\s+д(?:ня|ень|ату)|через\s+полночь|суточн|24\s*(?:час|ч\b)|на\s+сутки", re.I)
MASS_DELETE = re.compile(r"(?:удал|очист|сотр|убер|отмен)\w*.*\b(?:все|всё|всех)\b|\b(?:все|всё)\s+дежурств", re.I)
BULK_UNSCOPED = re.compile(r"\b(?:удал|очист|сотр|убер|отмен)\w*.*\bдежурства\b", re.I)
RECURRING = re.compile(r"\b(?:кажд\w*|еженедельно|ежедневно|по\s+(?:понедельникам|вторникам|средам|четвергам|пятницам|субботам|воскресеньям))", re.I)
DOTTED_INTERVAL = re.compile(r"(?<!\d)\d{1,2}\.\d{2}\s*[-–—]\s*\d{1,2}\.\d{2}(?!\d)")


def fold(value: str) -> str:
    return unicodedata.normalize('NFKC', value).casefold().replace('ё', 'е')


def is_duty_text(text: str | None) -> bool:
    return bool(text and DUTY_WORD.search(fold(text)))


def named_people(text: str, people: Iterable[str]) -> set[str]:
    """Only textual names; NEVER merge Сергей and Серёжа by heuristics."""
    clean = fold(text)
    result: set[str] = set()
    for person in people:
        n = fold(person).strip()
        if not n:
            continue
        forms = {n}
        if n.endswith(('а','я')) and len(n) > 2:
            s=n[:-1]
            forms.update({s+'ы', s+'и', s+'е', s+'у', s+'ой', s+'ей', s+'ю'})
        elif n.endswith('й') and len(n) > 2:
            s=n[:-1]
            forms.update({s+'я',s+'ю',s+'ем',s+'е'})
        elif n[-1].isalpha():
            forms.update({n+'а',n+'у',n+'е',n+'ом'})
        if any(re.search(r'(?<![а-яa-z0-9])'+re.escape(f)+r'(?![а-яa-z0-9])',clean) for f in forms):
            result.add(person)
    return result


def time_pairs(text: str) -> list[str]:
    return [f'{int(m.group(1)):02d}:{int(m.group(2)):02d}' for m in CLOCK.finditer(text)]


def text_safety_issue(text: str, people: Iterable[str]) -> str | None:
    """Before any AI, drafts or mutations: do not lose source people/times."""
    if not is_duty_text(text):
        return None
    names=named_people(text,people)
    if len(names)>1:
        return ('В сообщении несколько участников дежурств: '+', '.join(sorted(names))
                +'. Пришлите отдельную запись для каждого. Ничего не записано.')
    if MASS_DELETE.search(fold(text)) or BULK_UNSCOPED.search(fold(text)):
        return ('Массовое удаление дежурств в этом обновлении недоступно. '
                'Укажите одно дежурство и конкретную дату. Ничего не удалено.')
    if RECURRING.search(fold(text)):
        return ('Повторяющиеся дежурства не поддерживаются. '
                'Укажите одно дежурство на конкретную дату. Ничего не записано.')
    if DOTTED_INTERVAL.search(text):
        return 'Время дежурства укажите как 08:00–18:00, с двоеточиями. Ничего не записано.'
    if OVERNIGHT.search(fold(text)):
        return ('Суточные и ночные дежурства с окончанием на следующий день пока '
                'не поддерживаются. Укажите отдельное событие без перехода через полночь. Ничего не записано.')
    times=time_pairs(text)
    if len(times)>2:
        return 'В сообщении более двух временных отметок. Уточните один интервал. Ничего не записано.'
    if len(times)==2 and times[1]<=times[0]:
        return ('Окончание дежурства не позже начала. Дежурство через полночь '
                'автоматически не создаётся. Уточните дату окончания; запись не выполнена.')
    return None


def proposal_issue(category_key: str, intent_name: str, *, start_time: str | None,
                   end_time: str | None, start_date: str | None, end_date: str | None,
                   source_text: str | None = None) -> str | None:
    if category_key != 'duty':
        return None
    if intent_name == 'create_recurring':
        return 'Повторяющиеся дежурства пока не поддерживаются; укажите отдельную дату.'
    if intent_name != 'create_event':
        return None
    if end_date and end_date != start_date:
        return 'Многодневные дежурства пока не поддерживаются. Запись не выполнена.'
    if start_time and end_time and end_time<=start_time:
        return 'Время окончания дежурства должно быть позже начала в этот же день.'
    if source_text:
        if OVERNIGHT.search(fold(source_text)):
            return 'Ночные/суточные дежурства пока не поддерживаются.'
        pair=time_pairs(source_text)
        if len(pair)>2:
            return 'Слишком много временных отметок дежурства.'
        if len(pair)==2 and (start_time,end_time)!=tuple(pair):
            return 'ИИ не сохранил оба времени дежурства из исходного сообщения.'
    return None
