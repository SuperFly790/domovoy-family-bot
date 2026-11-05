"""Regression for family lesson import from natural Russian messages."""
import unittest
from app.weekly_schedule import (reconstruct_weekly_schedule, missing_source_intervals,
                                 source_intervals)
from app.models import ExtractedIntent, MessagePlan, IntentType


class WeeklyScheduleV082Tests(unittest.TestCase):
    PEOPLE = ['Тимур','Нина','Сергей','Оля']
    TEXT = ("Английский (Мария)\nНина: понедельник 15:40-16:20\n"
            "Пятница 18:00-18:40\nТимур: вторник и четверг 15:00-15:40")

    def test_three_templates_cover_four_weekly_occurrences(self):
        plan = reconstruct_weekly_schedule(self.TEXT, self.PEOPLE)
        self.assertIsNotNone(plan)
        entries = [(i.person,tuple(i.weekdays),i.start_time,i.end_time) for i in plan.actions]
        self.assertEqual(entries, [
            ('Нина',(0,),'15:40','16:20'),
            ('Нина',(4,),'18:00','18:40'),
            ('Тимур',(1,3),'15:00','15:40'),
        ])
        self.assertTrue(all(i.notes=='Преподаватель: Мария' for i in plan.actions))

    def test_abbreviations(self):
        plan = reconstruct_weekly_schedule('Английский Нина пн 15:40-16:20 пт 18:00-18:40 Тимур вт и чт 15:00-15:40',self.PEOPLE)
        self.assertEqual(len(plan.actions),3)

    def test_no_unmentioned_person_inferred(self):
        self.assertIsNone(reconstruct_weekly_schedule('Английский пн 15:40-16:20 пт 18:00-18:40',self.PEOPLE))

    def test_no_partial_schedule_without_days(self):
        self.assertIsNone(reconstruct_weekly_schedule('Английский Нина пн 15:40-16:20 и Тимур 18:00-18:40',self.PEOPLE))

    def test_ambiguous_multiple_subjects_not_forced(self):
        self.assertIsNone(reconstruct_weekly_schedule('Английский и танцы Нина пн 15:40-16:20 пт 18:00-18:40',self.PEOPLE))

    def test_destructive_request_does_not_get_converted_to_add(self):
        self.assertIsNone(reconstruct_weekly_schedule('Отмени английский Нина пн 15:40-16:20 пт 18:00-18:40',self.PEOPLE))

    def test_two_names_before_one_slot_not_assigned_to_last_person(self):
        self.assertIsNone(reconstruct_weekly_schedule(
            'Английский Тимур и Нина пн 15:40-16:20 пт 18:00-18:40', self.PEOPLE))

    def test_source_intervals_distinct(self):
        self.assertEqual(source_intervals(self.TEXT),{
            ('15:40','16:20'),('18:00','18:40'),('15:00','15:40')})

    def test_reconciled_plan_preserves_all_ranges(self):
        self.assertEqual(missing_source_intervals(self.TEXT,reconstruct_weekly_schedule(self.TEXT,self.PEOPLE)),set())

    def test_model_dropped_friday_is_detected(self):
        plan = MessagePlan(actions=[
            ExtractedIntent(intent=IntentType.CREATE_RECURRING,person='Нина',weekdays=[0,4],start_time='15:40',end_time='16:20'),
            ExtractedIntent(intent=IntentType.CREATE_RECURRING,person='Тимур',weekdays=[1,3],start_time='15:00',end_time='15:40')])
        self.assertEqual(missing_source_intervals(self.TEXT,plan),{('18:00','18:40')})

    def test_unknown_periods_not_assigned(self):
        self.assertIsNone(reconstruct_weekly_schedule('Нина: англ пн 15:40-16:20 пт 18:00-18:40',self.PEOPLE))


if __name__=='__main__': unittest.main()
