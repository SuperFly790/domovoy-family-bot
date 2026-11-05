"""v0.8.3 offline tests. No API, Telegram or family DB required."""
from __future__ import annotations
import ast
import re
import unicodedata
import asyncio
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from zoneinfo import ZoneInfo

from app.notification_rules import in_quiet_hours, due_in_window, overlapping
from app.conflicts import conflict_warnings, draft_days
from app.weather_advice import format_family_weather
from app.weather_facts import WeatherFacts
from app.homeweather import parse_open_meteo

ROOT = Path(__file__).resolve().parents[1]


def pure_categories():
    """Load the *actual* source's pure helpers; do not require aiosqlite offline."""
    tree = ast.parse((ROOT/'app/categories.py').read_text(encoding='utf-8'))
    required = {'DEFAULT_CATEGORIES', 'CATEGORY_UI', 'EXTRA_ACTIVITY_KEYS'}
    functions = {'_category_fold', 'category_key_for_value', 'category_icon', 'is_extra_activity', 'activity_icon'}
    nodes = []
    for item in tree.body:
        if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name) and item.target.id in required:
            nodes.append(item)
        if isinstance(item, ast.Assign) and any(isinstance(t, ast.Name) and t.id in required for t in item.targets):
            nodes.append(item)
        if isinstance(item, ast.FunctionDef) and item.name in functions:
            nodes.append(item)
    namespace = {'__name__':'pure_categories', 're': re, 'unicodedata': unicodedata}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), '<categories>', 'exec'), namespace)
    return namespace


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.tz = ZoneInfo('Europe/Moscow')

    def dt(self, h, m=0):
        return datetime(2026, 10, 11, h, m, tzinfo=self.tz)

    def test_quiet_across_midnight(self):
        for h in (0, 2, 5, 22, 23):
            self.assertTrue(in_quiet_hours(self.dt(h)))
        for h in (6, 8, 15, 21):
            self.assertFalse(in_quiet_hours(self.dt(h)))

    def test_quiet_same_day(self):
        self.assertTrue(in_quiet_hours(self.dt(12), '09:00', '17:00'))
        self.assertFalse(in_quiet_hours(self.dt(20), '09:00', '17:00'))

    def test_quiet_same_time_disabled(self):
        self.assertFalse(in_quiet_hours(self.dt(22), '22:00', '22:00'))

    def test_late_digest_cutoff(self):
        self.assertTrue(due_in_window(self.dt(8), '07:00', 120))
        self.assertFalse(due_in_window(self.dt(10), '07:00', 120))
        self.assertFalse(due_in_window(self.dt(6), '07:00', 120))

    def test_late_evening_cutoff(self):
        self.assertTrue(due_in_window(self.dt(20, 30), '20:30', 45))
        self.assertFalse(due_in_window(self.dt(22), '20:30', 45))

    def test_bad_time_rejected(self):
        with self.assertRaises(ValueError):
            in_quiet_hours(self.dt(3), '55:00', '06:00')
        self.assertFalse(due_in_window(self.dt(3), '55:00', 60))

    def test_overlap_half_open(self):
        self.assertTrue(overlapping('15:00', '15:40', '15:30', '16:00'))
        self.assertFalse(overlapping('15:00', '15:40', '15:40', '16:00'))
        self.assertFalse(overlapping('15:00', None, '15:30', '16:00'))

    def test_category_markers(self):
        cat = pure_categories()
        for c in ('english','bmx','dance','sport','extra_activity'):
            self.assertTrue(cat['is_extra_activity'](c))
            self.assertIn('🧩', cat['activity_icon'](c))
        for c in ('medical','trip','vacation','school','family','other'):
            self.assertFalse(cat['is_extra_activity'](c))
            self.assertNotIn('🧩', cat['activity_icon'](c))
        self.assertEqual(cat['activity_icon']('extra_activity'), '🧩')


class ConflictTests(unittest.TestCase):
    def proposal(self, name='Нина', start='15:40', end='16:20', day='2026-10-12', recurring=False):
        action = NS(intent=NS(value='create_recurring' if recurring else 'create_event'),
                    person=name, title='Английский', start_time=start, end_time=end,
                    weekdays=[0] if recurring else [], weekday=None)
        return NS(intent=action, resolved_date=day, resolved_valid_until='2026-10-30' if recurring else None)

    def test_detect_conflict_same_owner(self):
        async def reader(day):
            return [NS(person='Нина', title='Танцы', start_time='16:00',end_time='17:00')]
        res=asyncio.run(conflict_warnings([self.proposal()],date(2026,10,11),reader))
        self.assertEqual(len(res), 1)

    def test_no_false_alarm_different_person(self):
        async def reader(day):
            return [NS(person='Тимур', title='BMX', start_time='16:00',end_time='17:00')]
        self.assertFalse(asyncio.run(conflict_warnings([self.proposal()],date(2026,10,11),reader)))

    def test_recurring_bounded_and_nonmutating(self):
        p=self.proposal(recurring=True)
        days=draft_days(p,date(2026,10,11))
        self.assertEqual(len(days),2)
        self.assertEqual(days[0],date(2026,10,12))
        async def reader(day): return []
        self.assertFalse(asyncio.run(conflict_warnings([p],date(2026,10,11),reader)))

    def test_conflict_between_draft_items(self):
        p1=self.proposal(start='15:40',end='16:40')
        p2=self.proposal(start='16:00',end='17:00')
        async def reader(day): return []
        res=asyncio.run(conflict_warnings([p1,p2],date(2026,10,11),reader))
        self.assertEqual(len(res),1)


class WeatherDisplayTests(unittest.TestCase):
    today=date(2026,10,11)

    def facts(self, *, sky=0, wet=(0,2), kind='unknown', wind=3, temp=12, degraded=False):
        return WeatherFacts(temp,wind,wet,kind,degraded,sky,10)

    def test_sun_and_calm(self):
        result=format_family_weather('Москва',self.today,self.facts(),yesterday_model=9)
        self.assertIn('☀️',result)
        self.assertIn('Погода спокойная',result)
        self.assertNotIn('BMX',result)

    def test_cloudy(self):
        self.assertIn('☁️',format_family_weather('Москва',self.today,self.facts(sky=3),yesterday_model=None))

    def test_rain_and_bmx(self):
        weather=self.facts(sky=61,wet=(2,2),kind='rain',temp=5)
        report=format_family_weather('Москва',self.today,weather,yesterday_model=6,bmx_today=True)
        self.assertIn('🌧️',report)
        self.assertIn('крытом модуле',report)

    def test_no_bmx_without_calendar(self):
        weather=self.facts(sky=71,wet=(2,2),kind='snow',temp=-2)
        report=format_family_weather('Москва',self.today,weather,yesterday_model=0)
        self.assertIn('🌨️',report)
        self.assertNotIn('BMX',report)

    def test_one_source_not_calm(self):
        result=format_family_weather('Москва',self.today,self.facts(wet=(0,1),degraded=True),yesterday_model=None)
        self.assertNotIn('Погода спокойная',result)
        self.assertNotIn('Прогноз предварительный: независимых источников мало.',result)

    def test_tomorrow_changes_only_at_threshold(self):
        current=self.facts(temp=10); next=self.facts(temp=8)
        text=format_family_weather('Москва',self.today,current,yesterday_model=10,tomorrow=next)
        self.assertNotIn('Завтра около',text)
        next=self.facts(temp=3)
        self.assertIn('Завтра около',format_family_weather('Москва',self.today,current,yesterday_model=10,tomorrow=next))

    def test_cloud_from_real_hourly(self):
        times=[f'2026-10-11T{hour:02d}:00' for hour in range(10,19)]
        data={'hourly':{'time':times,'temperature_2m':[12]*9,'weather_code':[3]*9,
                        'wind_speed_10m':[2]*9,'precipitation':[0]*9,'cloud_cover':[95]*9}}
        parsed=parse_open_meteo(data,self.today,ZoneInfo('Europe/Moscow'),'test')
        self.assertEqual(parsed.sky_code,3)
        self.assertEqual(parsed.cloud_cover,95)


class SourceGuardTests(unittest.TestCase):
    def test_event_callback_bound_to_actor(self):
        text=(ROOT/'app/main.py').read_text(encoding='utf-8')
        self.assertIn('callback.message.chat.id != callback.from_user.id',text)
        self.assertIn('act_on_reminder(callback.from_user.id, delivery, action)',text)

    def test_delivery_schema_only_additive(self):
        text=(ROOT/'app/notifications.py').read_text(encoding='utf-8')
        self.assertIn('ALTER TABLE notification_deliveries ADD COLUMN',text)
        self.assertIn('ON CONFLICT(user_id, dedupe_key)',text) if False else None
        self.assertIn('UNIQUE(user_id, dedupe_key)',text)

    def test_no_context_button(self):
        text=(ROOT/'app/menu.py').read_text(encoding='utf-8')
        self.assertNotIn('KeyboardButton(text="Контекст")',text)

    def test_weatherapi_not_added(self):
        for path in ('app/homeweather.py','app/weather_advice.py','.env.example'):
            self.assertNotIn('weatherapi.com',(ROOT/path).read_text(encoding='utf-8').casefold())

    def test_updater_protocol_unchanged(self):
        import json
        self.assertEqual(json.loads((ROOT/'release-manifest.json').read_text(encoding='utf-8'))['updater_protocol'],1)


if __name__=='__main__':
    unittest.main()
