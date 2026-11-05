import asyncio
from datetime import datetime, date
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.homeweather import (SourceDay, aggregate, parse_open_meteo, parse_met, parse_yandex,
                             parse_yesterday_archive, format_weather, gather_weather, weather_due)
import httpx
import app.homeweather as hw

TZ = ZoneInfo('Europe/Moscow')
DAY = date(2026, 10, 10)


def open_meteo_data(day=DAY, temp=6, rain=0):
    times = [f'{day.isoformat()}T{h:02d}:00' for h in range(24)]
    return {'hourly': {'time': times, 'temperature_2m': [temp] * 24,
                       'wind_speed_10m': [2.0] * 24,
                       'precipitation': [rain] * 24,
                       'precipitation_probability': [25] * 24}}


def settings():
    return SimpleNamespace(family_timezone='Europe/Moscow', weather_latitude=55.7558,
                           weather_longitude=37.6176, weather_met_user_agent='',
                           weather_yandex_api_key='', weather_city='Москва')


class WeatherTests(unittest.TestCase):
    def setUp(self):
        hw._provider_backoff.clear()
        hw._cache.clear()
        hw._cache_failure.clear()
        hw._cache_locks.clear()
    def test_openmeteo_uses_day_hours_only(self):
        obj = open_meteo_data()
        obj['hourly']['temperature_2m'][:10] = [-10] * 10
        d = parse_open_meteo(obj, DAY, TZ, 'Open-Meteo')
        self.assertEqual(d.temp_day, 6)
        self.assertEqual(d.probability_max, 25)

    def test_invalid_provider_is_rejected(self):
        self.assertIsNone(parse_open_meteo({'hourly': {'time': [], 'temperature_2m': []}}, DAY, TZ, 'x'))

    def test_met_timestamp_timezone(self):
        series = []
        for h in range(8, 18):
            series.append({'time': f'{DAY.isoformat()}T{h:02d}:00:00+03:00',
                           'data': {'instant': {'details': {'air_temperature': 5, 'wind_speed': 3}},
                                    'next_1_hours': {'details': {'precipitation_amount': 0.2}}}})
        result = parse_met({'properties': {'timeseries': series}}, DAY, TZ)
        self.assertEqual(result.temp_day, 5)
        self.assertTrue(result.wet)

    def test_yandex_errors_fail_closed(self):
        obj = {'errors': [{'message': 'Forbidden'}], 'data': {'weatherByPoint': {'forecast': {'days': []}}}}
        self.assertIsNone(parse_yandex(obj, DAY))
        obj = {'data': {'weatherByPoint': {'forecast': {'days': [
            {'time': f'{DAY.isoformat()}T00:00:00+03:00',
             'summary': {'day': {'avgTemperature': 4, 'prec': 0, 'windSpeed': 3}}}
        ]}}}}
        self.assertEqual(parse_yandex(obj, DAY).temp_day, 4)

    def test_no_empty_fake_consensus(self):
        with self.assertRaises(ValueError): aggregate([])
        x = aggregate([SourceDay('source-one', 5, 3, False)])
        self.assertTrue(x['degraded'])
        self.assertIn('Нет независимого консенсуса', format_weather('Москва', DAY, x, yesterday_model=None))

    def test_spread_warning(self):
        a = aggregate([SourceDay('A', 0, 1, False, provider='a'), SourceDay('B', 9, 5, True, provider='b')])
        self.assertEqual(a['day_temp'], 4.5)
        self.assertEqual(a['temp_spread'], 9)
        self.assertIn('Разброс', format_weather('Москва', DAY, a, yesterday_model=1))

    def test_yesterday_archive_empty_instead_of_fake_obs(self):
        self.assertIsNone(parse_yesterday_archive({}, DAY, TZ))
        obj = open_meteo_data(DAY - __import__('datetime').timedelta(days=1), temp=-3)
        val = parse_yesterday_archive(obj, DAY - __import__('datetime').timedelta(days=1), TZ)
        self.assertEqual(val, -3)

    def test_schedule_and_midnight(self):
        self.assertTrue(weather_due(datetime(2026, 10, 10, 6, 0, tzinfo=TZ), '06:00', True))
        self.assertFalse(weather_due(datetime(2026, 10, 10, 5, 59, tzinfo=TZ), '06:00', True))
        self.assertFalse(weather_due(datetime(2026, 10, 10, 9, 0, tzinfo=TZ), '06:00', True))
        self.assertFalse(weather_due(datetime(2026, 10, 10, 6, 0, tzinfo=TZ), '06:00', False))

    def test_mock_network_success_and_provider_down(self):
        async def run():
            def handler(req: httpx.Request):
                if req.url.host == 'archive-api.open-meteo.com':
                    return httpx.Response(503)
                if req.url.params.get('models') == 'gfs_seamless':
                    return httpx.Response(429)
                return httpx.Response(200, json=open_meteo_data())
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                output = await gather_weather(settings(), datetime(2026, 10, 10, 6, 0, tzinfo=TZ), client)
            self.assertIn('Нет независимого консенсуса', output)
            self.assertIn('архивная модельная оценка недоступна', output)
        asyncio.run(run())

    def test_all_sources_fail_instead_of_weather_invention(self):
        async def run():
            def handler(req): return httpx.Response(503)
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                with self.assertRaisesRegex(ValueError, 'NO_VALID_WEATHER_SOURCES'):
                    await gather_weather(settings(), datetime(2026, 10, 10, 6, 0, tzinfo=TZ), client)
        asyncio.run(run())

    def test_integration_static_guards(self):
        s = (Path(__file__).resolve().parents[1] / 'app' / 'main.py').read_text(encoding='utf-8')
        self.assertLess(s.index('async def weather_command('), s.index('async def free_text('))
        self.assertIn('if await silent_deny(message):', s[s.index('async def weather_command('):s.index('async def free_text(')])
        self.assertIn('dedupe = f"weather:{now.date().isoformat()}"', s)
        self.assertIn('weather_due(now, settings.weather_morning_time, settings.weather_auto_send)', s)
        self.assertIn('await mark_notification_sent(uid, dedupe)', s)
        self.assertIn('await weather_pending_users(now.date())', s)
        self.assertIn('"WEATHER_RETRY_AFTER_COOLDOWN"', (Path(__file__).resolve().parents[1] / 'app' / 'homeweather.py').read_text(encoding='utf-8'))



class HardeningTests(unittest.TestCase):
    def setUp(self):
        hw._provider_backoff.clear()
        hw._cache.clear()
        hw._cache_failure.clear()
        hw._cache_locks.clear()

    def test_duplicate_models_do_not_outvote_met(self):
        result = aggregate([
            SourceDay('Auto', 10, 3, False, provider='open-meteo'),
            SourceDay('GFS', 10, 3, False, provider='open-meteo'),
            SourceDay('MET', 2, 3, True, provider='met-norway'),
        ])
        self.assertEqual(result['day_temp'], 6)
        self.assertEqual(result['independent_providers'], 2)
        self.assertEqual(result['wet_votes'], (1, 2))
        self.assertFalse(result['degraded'])

    def test_yandex_timestamp_crosses_local_midnight(self):
        payload = {'data': {'weatherByPoint': {'forecast': {'days': [
            {'time': '2026-10-09T22:00:00Z', 'summary': {'day': {
                'avgTemperature': 4, 'windSpeed': 2, 'prec': 4}}}
        ]}}}}
        obj = parse_yandex(payload, DAY, TZ)
        self.assertEqual(obj.temp_day, 4)
        self.assertFalse(obj.comparable_period)
        self.assertIsNone(obj.wet)
        with self.assertRaisesRegex(ValueError, 'NO_VALID_WEATHER_SOURCES'):
            aggregate([obj])

    def test_seven_of_nine_hours_required(self):
        obj = open_meteo_data()
        obj['hourly']['temperature_2m'][16:19] = [None] * 3
        self.assertIsNone(parse_open_meteo(obj, DAY, TZ, 'auto'))
        obj['hourly']['temperature_2m'][16] = 6
        self.assertIsNotNone(parse_open_meteo(obj, DAY, TZ, 'auto'))
        yesterday = DAY - __import__('datetime').timedelta(days=1)
        archive = open_meteo_data(yesterday)
        archive['hourly']['temperature_2m'][10:16] = [None] * 6
        self.assertIsNone(parse_yesterday_archive(archive, yesterday, TZ))

    def test_429_retry_after_has_bounded_cooldown(self):
        request = httpx.Request('GET', 'https://example.org')
        resp = httpx.Response(429, headers={'Retry-After': '900'}, request=request)
        self.assertEqual(hw._retry_seconds(httpx.HTTPStatusError('throttled', request=request, response=resp)), 900)
        resp = httpx.Response(429, headers={'Retry-After': '999999'}, request=request)
        self.assertEqual(hw._retry_seconds(httpx.HTTPStatusError('throttled', request=request, response=resp)), 3600)

    def test_independent_spread_even_if_degraded(self):
        result = aggregate([SourceDay('Auto', 0, 2, False, provider='open-meteo'),
                            SourceDay('GFS', 9, 2, True, provider='open-meteo')])
        self.assertTrue(result['degraded'])
        message = format_weather('Москва', DAY, result, yesterday_model=None)
        self.assertIn('Нет независимого консенсуса', message)
        self.assertIn('Разброс', message)
        self.assertIsNone(result['wet_votes'])

    def test_config_cache_separates_real_credentials(self):
        cfg = settings()
        cfg.weather_met_user_agent = 'Agent 1 example@example.com'
        a = hw._weather_key(cfg, DAY)
        cfg.weather_met_user_agent = 'Agent 2 example@example.com'
        b = hw._weather_key(cfg, DAY)
        self.assertNotEqual(a, b)
        cfg.weather_yandex_api_key = 'changed-test-key'
        self.assertNotEqual(b, hw._weather_key(cfg, DAY))
        self.assertNotIn('changed-test-key', str(hw._weather_key(cfg, DAY)))

    def test_cancelled_error_propagates(self):
        async def run():
            def handler(req):
                raise asyncio.CancelledError()
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                with self.assertRaises(asyncio.CancelledError):
                    await gather_weather(settings(), datetime(2026,10,10,6,tzinfo=TZ), client)
        asyncio.run(run())

    def test_static_digest_before_weather_and_opt_in(self):
        root = Path(__file__).resolve().parents[1]
        main = (root / 'app/main.py').read_text(encoding='utf-8')
        notifications = (root / 'app/notifications.py').read_text(encoding='utf-8')
        self.assertLess(main.index('# Morning digest:'), main.index('# Weather is LAST:'))
        self.assertIn('await weather_notification_tick(bot, now)', main)
        self.assertIn('await set_notification_pref(message.from_user.id, "weather_enabled", 1)', main)
        self.assertIn('p.weather_enabled=1', notifications)
        self.assertIn('COALESCE(d.attempt_count,0) < ?', notifications)
        self.assertIn('ALTER TABLE notification_preferences ADD COLUMN weather_enabled', notifications)
        self.assertIn('DEFAULT 0', notifications)

    def test_due_window_edge(self):
        self.assertTrue(weather_due(datetime(2026,10,10,8,59,59,tzinfo=TZ),'06:00',True))
        self.assertFalse(weather_due(datetime(2026,10,10,9,0,0,tzinfo=TZ),'06:00',True))

if __name__ == '__main__': unittest.main()
