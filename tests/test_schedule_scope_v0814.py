"""P0 regression contract: source text cannot authorize recurrence or duration."""
import copy
import unittest
from datetime import date
from app.schedule_scope import (
    is_creation, has_recurring, materialize, monday_for, parse_user_end,
    validate_scope, _payload_fingerprint,
)


def weekly(*, person='Тимур', category='BMX', weekday=0, title='Тренировка'):
    return {
        'intent': {'intent': 'create_recurring', 'person': person, 'title': title,
                   'category': category, 'weekdays': [weekday], 'weekday': None,
                   'start_time': '17:00', 'end_time': '19:00',
                   'date_expression': None, 'valid_until_expression': None},
        'resolved_date': None, 'resolved_end_date': None, 'resolved_valid_until': None,
        'validation_status': 'NEEDS_CONFIRMATION', 'validation_notes': [],
    }


def event(*, date_iso='2026-11-10', category='Дежурство'):
    return {
        'intent': {'intent': 'create_event', 'person': 'Серёжа', 'category': category,
                   'title': category, 'date_expression': date_iso, 'start_time': '08:00',
                   'end_time': '17:00', 'weekdays': []},
        'resolved_date': date_iso, 'resolved_end_date': None,
        'validation_status': 'NEEDS_CONFIRMATION', 'validation_notes': [],
    }


def batch(*items, replace=False):
    return {'proposal_kind': 'batch', 'source_type': 'text',
            'source_summary': 'Тестовая неделя', 'items': list(items),
            'validation_status': 'NEEDS_CONFIRMATION',
            'import_mode': 'replace' if replace else 'add'}


class ScopeContractTests(unittest.TestCase):
    def test_unconfirmed_bmx_fails_closed(self):
        raw = batch(weekly(), weekly(weekday=2), weekly(weekday=4))
        self.assertTrue(is_creation(raw))
        self.assertTrue(has_recurring(raw))
        with self.assertRaisesRegex(ValueError, 'SCOPE_REQUIRED'):
            validate_scope(raw, 11)

    def test_week_materializes_only_target_week(self):
        original = batch(weekly(), weekly(weekday=2), weekly(weekday=4))
        sealed = materialize(original, 'WEEK', actor_id=11, start='2026-11-09')
        self.assertEqual([x['resolved_date'] for x in sealed['items']],
                         ['2026-11-09', '2026-11-11', '2026-11-13'])
        self.assertTrue(all(x['intent']['intent'] == 'create_event' for x in sealed['items']))
        self.assertTrue(all(x['resolved_valid_until'] is None for x in sealed['items']))
        self.assertFalse(has_recurring(sealed))
        validate_scope(sealed, 11)
        self.assertTrue(has_recurring(original))
        self.assertNotIn('server_scope', original)

    def test_school_week_many_lessons(self):
        raw = batch(*(weekly(person='Нина', category='Школа', weekday=d,
                             title=f'Урок {d}-{n}') for d in range(5) for n in range(6)))
        sealed = materialize(raw, 'WEEK', actor_id=12, start='2026-11-09')
        self.assertEqual(len(sealed['items']), 30)
        self.assertTrue(all('2026-11-09' <= x['resolved_date'] <= '2026-11-15'
                            for x in sealed['items']))

    def test_regular_until_inclusive(self):
        raw = batch(weekly(weekday=1))
        sealed = materialize(raw, 'UNTIL_DATE', actor_id=11,
                             start='2026-11-09', end='2027-05-31')
        self.assertEqual(sealed['items'][0]['resolved_date'], '2026-11-09')
        self.assertEqual(sealed['items'][0]['resolved_valid_until'], '2027-05-31')
        validate_scope(sealed, 11)

    def test_forever_only_explicit(self):
        raw = batch(weekly())
        with self.assertRaisesRegex(ValueError, 'SCOPE_REQUIRED'):
            validate_scope(raw, 11)
        sealed = materialize(raw, 'FOREVER', actor_id=11, start='2026-11-09')
        self.assertIsNone(sealed['items'][0]['resolved_valid_until'])
        self.assertEqual(sealed['server_scope']['mode'], 'FOREVER')
        validate_scope(sealed, 11)

    def test_onetime_duty(self):
        raw = batch(event(date_iso='2026-11-09'), event(date_iso='2026-11-13'))
        sealed = materialize(raw, 'ONCE', actor_id=11)
        self.assertEqual(len(sealed['items']), 2)
        self.assertFalse(has_recurring(sealed))
        validate_scope(sealed, 11)
        with self.assertRaises(ValueError):
            materialize(batch(weekly()), 'ONCE', actor_id=11)

    def test_replacement_scope_window(self):
        raw = batch(weekly(), weekly(weekday=4), replace=True)
        sealed = materialize(raw, 'WEEK', actor_id=11, start='2026-11-09')
        sealed['replacement_scope'] = {'week_scope': {'start': '2026-11-09', 'end': '2026-11-15'}}
        sealed['server_scope']['payload_sha256'] = _payload_fingerprint(sealed)
        validate_scope(sealed, 11)
        sealed['replacement_scope']['week_scope']['end'] = '2027-11-15'
        sealed['server_scope']['payload_sha256'] = _payload_fingerprint(sealed)
        with self.assertRaisesRegex(ValueError, 'SCOPE_REPLACEMENT_OUTSIDE_WEEK'):
            validate_scope(sealed, 11)

    def test_forever_replace_forbidden(self):
        with self.assertRaises(ValueError):
            materialize(batch(weekly(), replace=True), 'FOREVER',
                        actor_id=11, start='2026-11-09')
        with self.assertRaises(ValueError):
            materialize(batch(weekly(), replace=True), 'UNTIL_DATE',
                        actor_id=11, start='2026-11-09', end='2027-05-31')

    def test_mixed_weekly_dated_blocked(self):
        with self.assertRaisesRegex(ValueError, 'Смешанные'):
            materialize(batch(weekly(), event()), 'WEEK', actor_id=11, start='2026-11-09')

    def test_forged_or_changed_payload_blocked(self):
        raw = materialize(batch(weekly()), 'WEEK', actor_id=11, start='2026-11-09')
        changed = copy.deepcopy(raw)
        changed['items'][0]['resolved_date'] = '2027-10-01'
        with self.assertRaisesRegex(ValueError, 'SCOPE_STALE_PAYLOAD'):
            validate_scope(changed, 11)
        with self.assertRaisesRegex(ValueError, 'SCOPE_INVALID_OWNER'):
            validate_scope(raw, 12)

    def test_week_crosses_new_year(self):
        self.assertEqual(monday_for(date(2027, 1, 1)).isoformat(), '2026-12-28')
        self.assertEqual(monday_for(date(2027, 1, 1), 1).isoformat(), '2027-01-04')
        sealed = materialize(batch(weekly(weekday=4)), 'WEEK', actor_id=11, start='2026-12-28')
        self.assertEqual(sealed['items'][0]['resolved_date'], '2027-01-01')

    def test_bad_date_and_boundary(self):
        self.assertEqual(parse_user_end('31.05.2027'), '2027-05-31')
        with self.assertRaises(ValueError):
            parse_user_end('31.02.2027')
        with self.assertRaises(ValueError):
            materialize(batch(weekly()), 'UNTIL_DATE', actor_id=11,
                        start='2026-11-09', end='2026-11-08')
        with self.assertRaises(ValueError):
            materialize(batch(weekly()), 'WEEK', actor_id=11, start='2026-11-10')

    def test_single_recurring_to_atomic_batch(self):
        sealed = materialize(weekly(weekday=0), 'WEEK', actor_id=11, start='2026-11-09')
        self.assertEqual(sealed['proposal_kind'], 'batch')
        self.assertEqual(len(sealed['items']), 1)
        validate_scope(sealed, 11)

    def test_dated_import_replacement_keeps_once_mode(self):
        original = batch(event(date_iso='2026-11-09'), replace=True)
        sealed = materialize(original, 'ONCE', actor_id=11)
        validate_scope(sealed, 11)
        self.assertEqual(sealed['import_mode'], 'replace')


if __name__ == '__main__':
    unittest.main()
