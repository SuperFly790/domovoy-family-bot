"""Transactional revalidation of duty batches, against a controlled agenda reader."""
from datetime import datetime, timedelta
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from app.domain import _validate_duty_batch_tx
from app.models import BatchProposalPayload, BatchSourceType, ExtractedIntent, IntentType, ProposalPayload


class DutyBatchAtomicGateTests(unittest.IsolatedAsyncioTestCase):
    def date_iso(self, days=2):
        return (datetime.now(ZoneInfo('Europe/Moscow')).date() + timedelta(days=days)).isoformat()

    def batch(self, date1=None, date2=None):
        dates = [date1 or self.date_iso(), date2 or self.date_iso(3)]
        payloads = []
        for d in dates:
            payloads.append(ProposalPayload(
                intent=ExtractedIntent(
                    intent=IntentType.CREATE_EVENT, person='Серёжа',
                    category='Дежурство', title='Дежурство',
                    date_expression=d, start_time='08:00', end_time='18:00',
                ), resolved_date=d, validation_status='NEEDS_CONFIRMATION',
            ))
        return BatchProposalPayload(
            source_type=BatchSourceType.TEXT,
            source_summary='Дежурства · Серёжа', items=payloads,
            validation_status='NEEDS_CONFIRMATION', import_mode='add',
        )

    async def validate(self, batch, saved):
        with patch('app.agenda.agenda_for_date', new=AsyncMock(return_value=saved)) as mock_reader:
            await _validate_duty_batch_tx(object(), batch)
            self.assertEqual(mock_reader.await_count, len(batch.items))

    async def test_no_conflicts_accepted(self):
        await self.validate(self.batch(), [])

    async def test_existing_duty_even_without_clock_is_rejected(self):
        saved=[SimpleNamespace(person='Серёжа', category_key='duty',category='Дежурство',
                               start_time=None,end_time=None,title='Дежурство')]
        with self.assertRaisesRegex(ValueError, 'EXISTING_DUTY'):
            await self.validate(self.batch(), saved)

    async def test_existing_other_category_overlapping_is_rejected(self):
        saved=[SimpleNamespace(person='Серёжа', category_key='english',category='Английский',
                               start_time='17:00',end_time='19:00', title='Английский')]
        with self.assertRaisesRegex(ValueError, 'CONFLICT_AFTER_PREVIEW'):
            await self.validate(self.batch(),saved)

    async def test_different_person_does_not_block(self):
        saved=[SimpleNamespace(person='Тимур', category_key='duty',category='Дежурство',
                               start_time='08:00',end_time='18:00',title='Дежурство')]
        await self.validate(self.batch(),saved)

    async def test_adjacent_time_is_not_overlap(self):
        saved=[SimpleNamespace(person='Серёжа', category_key='sport',category='Спорт',
                               start_time='18:00',end_time='19:00',title='Спорт')]
        await self.validate(self.batch(),saved)

    async def test_duplicate_day_in_batch_refused(self):
        day=self.date_iso(3)
        with self.assertRaisesRegex(ValueError,'DUPLICATED_DATE'):
            await self.validate(self.batch(day,day),[])

    async def test_past_day_at_confirm_refused(self):
        day=(datetime.now(ZoneInfo('Europe/Moscow')).date()-timedelta(days=1)).isoformat()
        with self.assertRaisesRegex(ValueError,'DATE_IN_PAST'):
            await self.validate(self.batch(day,self.date_iso(4)),[])

    async def test_replace_mode_refused(self):
        b=self.batch().model_copy(update={'import_mode':'replace'})
        with self.assertRaisesRegex(ValueError,'INVALID_SCOPE'):
            await self.validate(b,[])

    async def test_category_tamper_refused(self):
        b=self.batch()
        b.items[0].intent.category='Спорт'
        b.items[0].intent.title='Спорт'
        with self.assertRaisesRegex(ValueError,'UNEXPECTED_ENTRY'):
            await self.validate(b,[])


if __name__ == '__main__': unittest.main()
