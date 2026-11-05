"""Offline v0.8.1 weather acceptance, network entirely mocked."""
import asyncio
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo
import sys
import unittest
import httpx
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.homeweather import parse_open_meteo, weather_text
from app.weather_facts import WeatherFacts
from app.weather_advice import format_family_weather
import app.homeweather as wx

DAY = date(2026, 10, 11)
TZ = ZoneInfo('Europe/Moscow')
def facts(temp=5, wet=None, kind='unknown', degraded=False):
    return WeatherFacts(float(temp), 3, wet, kind, degraded)

def payload(t1=10,t2=4,code=61):
    stamps = [f'{day.isoformat()}T{h:02d}:00' for day in (DAY,DAY+timedelta(days=1)) for h in range(24)]
    n=len(stamps)
    return {'hourly':{'time':stamps,'temperature_2m':[t1]*24+[t2]*24,
                      'wind_speed_10m':[2]*n,'precipitation':[0]*24+[0.3]*24,
                      'precipitation_probability':[10]*24+[80]*24,
                      'weather_code':[0]*24+[code]*24}}

def settings():
    return SimpleNamespace(family_timezone='Europe/Moscow',weather_latitude=55.7558,
                           weather_longitude=37.6176,weather_met_user_agent='',
                           weather_yandex_api_key='',weather_city='Москва')

class WeatherFamily081(unittest.TestCase):
    def setUp(self):
        wx._provider_backoff.clear();wx._cache.clear();wx._cache_failure.clear();wx._cache_locks.clear()
    def test_no_bmx_without_calendar(self):
        s=format_family_weather('Москва',DAY,facts(-5,(1,1),'snow'),yesterday_model=1,bmx_today=False)
        self.assertNotIn('BMX',s)
        self.assertIn('снег',s)
    def test_bmx_schedule_and_bad_weather(self):
        s=format_family_weather('Москва',DAY,facts(1,(1,1),'rain'),yesterday_model=2,bmx_today=True)
        self.assertIn('BMX',s);self.assertIn('крытом модуле',s)
    def test_bmx_dry_warm_no_extra_advice(self):
        s=format_family_weather('Москва',DAY,facts(19,(0,1),'none'),yesterday_model=18,bmx_today=True)
        self.assertNotIn('BMX',s)
    def test_no_invented_precipitation_type(self):
        s=format_family_weather('Москва',DAY,facts(-12,(1,1),'unknown'),yesterday_model=None)
        self.assertIn('осадки',s);self.assertNotIn('снег',s);self.assertNotIn('дождь',s)
    def test_tomorrow_threshold(self):
        s=format_family_weather('Москва',DAY,facts(10,(0,1),'none'),yesterday_model=9,
                                tomorrow=facts(7,(0,1),'none'))
        self.assertNotIn('Завтра около',s)
        s=format_family_weather('Москва',DAY,facts(10,(0,1),'none'),yesterday_model=9,
                                tomorrow=facts(4,(0,1),'none'))
        self.assertIn('Завтра около',s)
    def test_critical_temp_comparison(self):
        self.assertIn('Примерно как вчера',format_family_weather('М',DAY,facts(10),yesterday_model=9))
        self.assertIn('Немного холоднее',format_family_weather('М',DAY,facts(8),yesterday_model=10))
        self.assertIn('Заметно холоднее',format_family_weather('М',DAY,facts(5),yesterday_model=10))
        self.assertIn('Резко холоднее',format_family_weather('М',DAY,facts(0),yesterday_model=10))
    def test_phase_from_weather_code_not_negative_temperature(self):
        obj=payload(code=71)
        res=parse_open_meteo(obj,DAY+timedelta(days=1),TZ,'OM')
        self.assertEqual(res.precip_kind,'snow')
        obj['hourly']['weather_code']=[None]*48
        res=parse_open_meteo(obj,DAY+timedelta(days=1),TZ,'OM')
        self.assertEqual(res.precip_kind,'unknown')
    def test_incomplete_dry_precip_cannot_vote_dry(self):
        obj=payload()
        obj['hourly']['precipitation'][17:19]=[None,None]
        res=parse_open_meteo(obj,DAY,TZ,'OM')
        self.assertIsNone(res.wet)
    def test_short_no_provider_diagnostics(self):
        s=format_family_weather('М',DAY,facts(5,(1,2),'unknown',True),yesterday_model=None)
        self.assertLess(len(s),500)
        for forbidden in ('медиана','Модели/источники','из 2 провайдеров'):
            self.assertNotIn(forbidden,s)
    def test_mock_two_days_and_followup(self):
        async def run():
            def handler(req):
                if req.url.host=='archive-api.open-meteo.com':return httpx.Response(503)
                return httpx.Response(200,json=payload())
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                now=datetime(2026,10,11,6,tzinfo=TZ)
                today=await weather_text(settings(),now,client,mode='family',bmx_today=False)
                tomorrow=await weather_text(settings(),now,client,mode='tomorrow',bmx_today=True)
                self.assertIn('Сегодня',today)
                self.assertIn('Завтра',tomorrow)
                self.assertIn('дожд',tomorrow)
                self.assertIn('BMX',tomorrow)
        asyncio.run(run())
if __name__=='__main__':unittest.main()
