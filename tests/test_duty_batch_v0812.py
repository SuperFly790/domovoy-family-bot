"""Regression contract for deterministic bulk duty creation (no Telegram, no LLM)."""
import unittest
from datetime import date
from pathlib import Path

from app.duty_batch import DutyBatchError, looks_like_duty_batch, parse_duty_batch

PEOPLE = ['Серёжа', 'Оля', 'Тимур', 'Нина', 'Семья']
TODAY = date(2026, 10, 24)


class DutyBatchV0812Tests(unittest.TestCase):
    def parse(self, text):
        return parse_duty_batch(text, PEOPLE, today=TODAY)

    def test_two_dated_shifts_with_individual_clocks(self):
        batch = self.parse('Серёжа дежурства:\n28.10.2026 08:00–18:00\n31.10.2026 09:00-17:00')
        self.assertEqual(batch.person, 'Серёжа')
        self.assertEqual([(x.day.isoformat(),x.start_time,x.end_time) for x in batch.entries],
                         [('2026-10-28','08:00','18:00'),('2026-10-31','09:00','17:00')])
        self.assertFalse(batch.year_inferred)

    def test_comma_separated_without_time_no_implied_overnight(self):
        batch = self.parse('Серёжа дежурства: 28.10.2026, 31.10.2026')
        self.assertEqual(len(batch.entries), 2)
        self.assertTrue(all(x.start_time is None and x.end_time is None for x in batch.entries))

    def test_short_dates_resolve_future_and_mark_assumed_year(self):
        batch = self.parse('дежурства Серёжа 31.10 и 02.11')
        self.assertEqual([x.day.isoformat() for x in batch.entries], ['2026-10-31','2026-11-02'])
        self.assertTrue(batch.year_inferred)

    def test_year_rollover_is_not_silent(self):
        batch = self.parse('Серёжа дежурства 28.12, 02.01')
        self.assertEqual([x.day.isoformat() for x in batch.entries], ['2026-12-28','2027-01-02'])
        self.assertTrue(batch.year_inferred)

    def test_reject_past_explicit_date(self):
        with self.assertRaises(DutyBatchError):
            self.parse('Серёжа дежурства 01.10.2026, 28.10.2026')

    def test_reject_multiple_owners(self):
        with self.assertRaises(DutyBatchError):
            self.parse('Серёжа Оля дежурства 28.10.2026, 31.10.2026')

    def test_reject_unnamed_owner(self):
        with self.assertRaises(DutyBatchError):
            self.parse('Добавить дежурства: 28.10.2026, 31.10.2026')

    def test_reject_duplicate_date(self):
        with self.assertRaises(DutyBatchError):
            self.parse('Серёжа дежурства 28.10.2026, 28.10.2026')

    def test_reject_mixed_timed_and_untimed(self):
        with self.assertRaises(DutyBatchError):
            self.parse('Серёжа дежурства 28.10.2026 08:00-18:00; 31.10.2026')

    def test_reject_overnight(self):
        with self.assertRaises(DutyBatchError):
            self.parse('Серёжа дежурства 28.10.2026 20:00-08:00; 31.10.2026 08:00-18:00')

    def test_reject_range(self):
        with self.assertRaises(DutyBatchError):
            self.parse('Серёжа дежурства 28.10.2026-31.10.2026')

    def test_reject_invented_generic_timing(self):
        with self.assertRaises(DutyBatchError):
            self.parse('Серёжа дежурства 08:00–18:00: 28.10.2026, 31.10.2026')

    def test_reject_single_end_time(self):
        with self.assertRaises(DutyBatchError):
            self.parse('Серёжа дежурства: 28.10.2026 08:00, 31.10.2026 08:00-18:00')

    def test_dont_intercept_read_query(self):
        self.assertFalse(looks_like_duty_batch('Покажи дежурства Серёжи 28.10.2026 и 31.10.2026'))

    def test_dont_intercept_delete(self):
        self.assertFalse(looks_like_duty_batch('Удали дежурства Серёжи 28.10.2026 и 31.10.2026'))

    def test_limit_is_enforced(self):
        with self.assertRaises(DutyBatchError):
            parse_duty_batch('Серёжа дежурства: 28.10.2026, 29.10.2026, 30.10.2026',
                             PEOPLE,today=TODAY,limit=2)

    def test_no_wrong_source_routing(self):
        main = (Path(__file__).resolve().parents[1]/'app'/'main.py').read_text(encoding='utf-8')
        menu = (Path(__file__).resolve().parents[1]/'app'/'menu.py').read_text(encoding='utf-8')
        self.assertIn('KeyboardButton(text="🩺 Дежурства")', menu)
        self.assertLess(main.index('if looks_like_duty_batch(text):'),
                        main.index('issue = text_safety_issue(text, await get_people())'))
        self.assertIn('await create_proposal(uid, inbox_id, text, batch.model_dump',main)


if __name__ == '__main__':
    unittest.main()
