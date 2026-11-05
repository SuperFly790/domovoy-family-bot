"""Regression coverage for FIX2; uses isolated temporary DB via test_runtime."""
import unittest
from datetime import date, timedelta
from tests import test_runtime as _runtime


class Fix2Regression(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await _runtime.RuntimeTests.asyncSetUp(self)
        from app.db import add_person
        await add_person('Тимур', kind='child')

    async def test_cyrillic_person_and_activity_lookup(self):
        from app.db import connection, person_id, infer_person_for_activity
        from app.agenda import agenda_for_date
        target = date.today() + timedelta(days=3)
        async with connection() as db:
            await db.execute("INSERT INTO events(person_id,category,category_key,title,event_date,timezone) VALUES(?,?,?,?,?,?)",
                             (await person_id('Тимур', db=db), 'Танцы', 'dance', 'Танцы', target.isoformat(), 'Europe/Moscow'))
            await db.commit()
        self.assertEqual(await infer_person_for_activity('танцы'), 'Тимур')
        self.assertTrue(any(x.title == 'Танцы' for x in await agenda_for_date(target, 'тимур')))

    async def test_expired_bmx_does_not_block_new_template(self):
        from app.db import connection, person_id
        from app.domain import _apply_payload_tx
        from app.models import ProposalPayload, ExtractedIntent, IntentType
        today = date.today()
        async with connection() as db:
            pid = await person_id('Тимур', db=db)
            await db.execute("INSERT INTO schedule_templates(person_id,category,category_key,title,weekday,start_time,end_time,timezone,valid_until) VALUES(?,?,?,?,?,?,?,?,?)",
                             (pid, 'BMX', 'bmx', 'BMX', 4, '17:30', '19:00', 'Europe/Moscow', (today-timedelta(days=1)).isoformat()))
            payload = ProposalPayload(intent=ExtractedIntent(intent=IntentType.CREATE_RECURRING, person='Тимур', category='BMX', title='BMX', weekday=4, start_time='17:30', end_time='19:00'),
                                      resolved_date=today.isoformat(), validation_status='SAFE')
            await _apply_payload_tx(db, payload, 1, 1001, skip_existing=True)
            row = await (await db.execute('SELECT COUNT(*) FROM schedule_templates')).fetchone()
            self.assertEqual(row[0], 2)
            await db.rollback()

    async def test_replace_recurring_uses_unbounded_template_scope(self):
        from app.db import connection, person_id
        from app.domain import _apply_batch_replace_scope_tx, batch_replace_impact
        from app.models import BatchProposalPayload, BatchSourceType, ProposalPayload, ExtractedIntent, IntentType
        target = (date.today()+timedelta(days=7)).isoformat()
        async with connection() as db:
            pid = await person_id('Тимур', db=db)
            await db.execute("INSERT INTO schedule_templates(person_id,category,category_key,title,weekday,start_time,timezone) VALUES(?,?,?,?,?,?,?)",
                             (pid, 'BMX', 'bmx', 'BMX', 4, '17:30', 'Europe/Moscow'))
            # The preview uses a separate connection; make the fixture visible to it.
            await db.commit()
            payload = BatchProposalPayload(source_type=BatchSourceType.TEXT, validation_status='SAFE', import_mode='replace',
                items=[ProposalPayload(intent=ExtractedIntent(intent=IntentType.CREATE_RECURRING, person='Тимур', category='BMX', title='BMX', weekday=4, start_time='18:00'), resolved_date=target, validation_status='SAFE')])
            impact = await batch_replace_impact(payload)
            self.assertNotIn("blocked", impact)
            payload.replacement_scope = impact
            await _apply_batch_replace_scope_tx(db, payload, 1, 1001)
            row = await (await db.execute('SELECT active FROM schedule_templates LIMIT 1')).fetchone()
            self.assertEqual(row[0], 0)
            await db.rollback()
