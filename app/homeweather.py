"""Deterministic HomeWeather v0.2 source preview (no LLM, no Telegram token usage).

10:00–18:59 local-day forecast, minimum 7 distinct hourly samples.
Independent consensus counts providers, not model variants. Yandex daypart
summary is context-only unless a comparable hourly contract is verified.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from email.utils import parsedate_to_datetime
import hashlib
import logging
import math
import statistics
import time as clock
from zoneinfo import ZoneInfo

import httpx

log = logging.getLogger(__name__)
_OPEN_METEO = "https://api.open-meteo.com/v1/forecast"
_ARCHIVE = "https://archive-api.open-meteo.com/v1/archive"
_MET = "https://api.met.no/weatherapi/locationforecast/2.0/compact"
_YANDEX = "https://api.weather.yandex.ru/graphql/query"
_CLIENT_TIMEOUT = httpx.Timeout(12.0, connect=5.0)
_OVERALL_SECONDS = 20
_DAY_HOURS = range(10, 19)  # 10:00 through 18:59; nine hourly samples
_MIN_HOURS = 7


@dataclass(frozen=True)
class SourceDay:
    name: str
    temp_day: float | None
    wind_max_ms: float | None
    wet: bool | None
    rain_mm: float | None = None
    probability_max: float | None = None
    is_model: bool = True
    provider: str = "other"
    comparable_period: bool = True
    precip_kind: str = "unknown"
    sky_code: int | None = None
    cloud_cover: float | None = None


def number(value, lo: float = -100.0, hi: float = 500.0) -> float | None:
    try:
        if value is None or isinstance(value, bool):
            return None
        f = float(value)
        return f if math.isfinite(f) and lo <= f <= hi else None
    except (TypeError, ValueError, OverflowError):
        return None


def _local_stamp(value: str, tz: ZoneInfo) -> datetime | None:
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt.replace(tzinfo=tz) if dt.tzinfo is None else dt.astimezone(tz)
    except (TypeError, ValueError, AttributeError):
        return None


def _at_date(value: str, tz: ZoneInfo) -> date | None:
    dt = _local_stamp(value, tz)
    return dt.date() if dt else None


def _day_hour(value: str, target: date, tz: ZoneInfo) -> int | None:
    dt = _local_stamp(value, tz)
    return dt.hour if dt and dt.date() == target and dt.hour in _DAY_HOURS else None


def _hour_in_day(iso: str, target: date, tz: ZoneInfo, start: int = 10, end: int = 19) -> bool:
    dt = _local_stamp(iso, tz)
    return bool(dt and dt.date() == target and start <= dt.hour < end)


def parse_open_meteo(payload: dict, day: date, tz: ZoneInfo, source: str) -> SourceDay | None:
    hourly = payload.get("hourly") or {}
    times = hourly.get("time") or []
    if not isinstance(times, list):
        return None
    raw_t = hourly.get("temperature_2m") or []
    raw_w = hourly.get("wind_speed_10m") or []
    raw_p = hourly.get("precipitation") or []
    raw_prob = hourly.get("precipitation_probability") or []
    raw_code = hourly.get("weather_code") or []
    raw_cloud = hourly.get("cloud_cover") or []
    temperatures: dict[int, float] = {}
    winds: dict[int, float] = {}
    precip: dict[int, float] = {}
    probs: dict[int, float] = {}
    phases: dict[int, str] = {}
    sky_codes: dict[int, int] = {}
    cloud_samples: dict[int, float] = {}
    for i, stamp in enumerate(times):
        hour = _day_hour(stamp, day, tz)
        if hour is None:
            continue
        t = number(raw_t[i], -90, 65) if i < len(raw_t) else None
        w = number(raw_w[i], 0, 100) if i < len(raw_w) else None
        r = number(raw_p[i], 0, 500) if i < len(raw_p) else None
        p = number(raw_prob[i], 0, 100) if i < len(raw_prob) else None
        if t is not None: temperatures[hour] = t
        if w is not None: winds[hour] = w
        if r is not None: precip[hour] = r
        if p is not None: probs[hour] = p
        cloud = number(raw_cloud[i], 0, 100) if i < len(raw_cloud) else None
        if cloud is not None: cloud_samples[hour] = cloud
        code = number(raw_code[i], 0, 99) if i < len(raw_code) else None
        if code is not None:
            c = int(code)
            sky_codes[hour] = c
            if c in {51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82}: phases[hour] = "rain"
            elif c in {71, 73, 75, 77, 85, 86}: phases[hour] = "snow"
            elif c in {0, 1, 2, 3, 45, 48}: phases[hour] = "none"
            else: phases[hour] = "unknown"
    if len(temperatures) < _MIN_HOURS:
        return None
    # An incomplete precipitation window cannot certify a dry day.
    total = sum(precip.values()) if len(precip) >= _MIN_HOURS else None
    if len(precip) < len(_DAY_HOURS) and (total is None or total < 0.5): total = None
    seen = {v for v in phases.values() if v in {"rain", "snow"}}
    kind = (next(iter(seen)) if len(seen) == 1 else "sleet" if len(seen) > 1 else "unknown")
    return SourceDay(source, round(statistics.mean(temperatures.values()), 1),
                     max(winds.values()) if winds else None,
                     total >= 0.5 if total is not None else None,
                     total, max(probs.values()) if probs else None, provider="open-meteo", precip_kind=kind,
                     sky_code=statistics.mode(sky_codes.values()) if len(sky_codes) >= _MIN_HOURS else None,
                     cloud_cover=round(statistics.mean(cloud_samples.values())) if len(cloud_samples) >= _MIN_HOURS else None)


def parse_met(payload: dict, day: date, tz: ZoneInfo) -> SourceDay | None:
    timeseries = ((payload.get("properties") or {}).get("timeseries") or [])
    temps: dict[int, float] = {}
    winds: dict[int, float] = {}
    precip: dict[int, float] = {}
    for item in timeseries:
        if not isinstance(item, dict):
            continue
        hour = _day_hour(item.get("time"), day, tz)
        if hour is None:
            continue
        data = item.get("data") or {}
        details = (data.get("instant") or {}).get("details") or {}
        t = number(details.get("air_temperature"), -90, 65)
        w = number(details.get("wind_speed"), 0, 100)
        p = number(((data.get("next_1_hours") or {}).get("details") or {}).get("precipitation_amount"), 0, 500)
        if t is not None: temps[hour] = t
        if w is not None: winds[hour] = w
        if p is not None: precip[hour] = p
    if len(temps) < _MIN_HOURS:
        return None
    total = sum(precip.values()) if len(precip) >= _MIN_HOURS else None
    if len(precip) < len(_DAY_HOURS) and (total is None or total < 0.5): total = None
    return SourceDay("MET Norway", round(statistics.mean(temps.values()), 1),
                     max(winds.values()) if winds else None,
                     total >= 0.5 if total is not None else None,
                     total, provider="met-norway")


def parse_yandex(payload: dict, day: date, tz: ZoneInfo | None = None) -> SourceDay | None:
    # Yandex GraphQL contract is UNVERIFIED against a live subscription.
    # Summary.day's time window differs from 10–18; context only, no votes.
    tz = tz or ZoneInfo("Europe/Moscow")
    if payload.get("errors"):
        return None
    days = (((payload.get("data") or {}).get("weatherByPoint") or {}).get("forecast") or {}).get("days") or []
    for value in days:
        if not isinstance(value, dict) or _at_date(value.get("time"), tz) != day:
            continue
        day_data = (value.get("summary") or {}).get("day") or {}
        temp = number(day_data.get("avgTemperature"), -90, 65)
        wind = number(day_data.get("windSpeed"), 0, 100)
        if temp is not None:
            return SourceDay("Яндекс Погода (дневная сводка)", temp, wind, None,
                             provider="yandex", comparable_period=False)
    return None


def parse_yesterday_archive(payload: dict, yesterday: date, tz: ZoneInfo) -> float | None:
    hourly = payload.get("hourly") or {}
    temps: dict[int, float] = {}
    for stamp, value in zip(hourly.get("time") or [], hourly.get("temperature_2m") or []):
        hour = _day_hour(stamp, yesterday, tz)
        if hour is not None:
            t = number(value, -90, 65)
            if t is not None: temps[hour] = t
    return round(statistics.mean(temps.values()), 1) if len(temps) >= _MIN_HOURS else None


def _provider_reduce(group: list[SourceDay]) -> SourceDay:
    temps = [s.temp_day for s in group if s.temp_day is not None]
    winds = [s.wind_max_ms for s in group if s.wind_max_ms is not None]
    probs = [s.probability_max for s in group if s.probability_max is not None]
    wets = [s.wet for s in group if s.wet is not None]
    kinds = {s.precip_kind for s in group if s.precip_kind in {"rain", "snow", "sleet"}}
    skies = [s.sky_code for s in group if s.sky_code is not None]
    clouds = [s.cloud_cover for s in group if s.cloud_cover is not None]
    kind = next(iter(kinds)) if len(kinds) == 1 else "sleet" if len(kinds) > 1 else "unknown"
    return SourceDay(group[0].name, statistics.median(temps),
                     statistics.median(winds) if winds else None,
                     (sum(wets) > len(wets) / 2 if sum(wets) != len(wets) / 2 else None) if wets else None,
                     probability_max=max(probs) if probs else None,
                     provider=group[0].provider, precip_kind=kind,
                     sky_code=statistics.mode(skies) if skies else None,
                     cloud_cover=round(statistics.median(clouds)) if clouds else None)


def aggregate(sources: list[SourceDay]) -> dict:
    comparable = [s for s in sources if s.temp_day is not None and s.comparable_period]
    if not comparable:
        raise ValueError("NO_VALID_WEATHER_SOURCES")
    groups: dict[str, list[SourceDay]] = {}
    for source in comparable:
        groups.setdefault(source.provider, []).append(source)
    reduced = [_provider_reduce(group) for group in groups.values()]
    temps = [s.temp_day for s in reduced]
    winds = [s.wind_max_ms for s in reduced if s.wind_max_ms is not None]
    wets = [s.wet for s in reduced if s.wet is not None]
    probs = [s.probability_max for s in reduced if s.probability_max is not None]
    kinds = {s.precip_kind for s in reduced if s.precip_kind in {"rain", "snow", "sleet"}}
    skies = [s.sky_code for s in reduced if s.sky_code is not None]
    clouds = [s.cloud_cover for s in reduced if s.cloud_cover is not None]
    kind = next(iter(kinds)) if len(kinds) == 1 else "sleet" if len(kinds) > 1 else "unknown"
    return {
        "precip_kind": kind,
        "sky_code": statistics.mode(skies) if skies else None,
        "cloud_cover": round(statistics.median(clouds)) if clouds else None,
        "day_temp": round(statistics.median(temps), 1),
        "temp_spread": round(max(s.temp_day for s in comparable) - min(s.temp_day for s in comparable), 1),
        "provider_spread": round(max(temps) - min(temps), 1),
        "wind_max_ms": round(statistics.median(winds), 1) if winds else None,
        "wet_votes": (sum(wets), len(wets)) if wets else None,
        "prob_max": max(probs) if probs else None,
        "source_names": [s.name for s in comparable],
        "context_names": [s.name for s in sources if not s.comparable_period],
        "degraded": len(groups) < 2,
        "independent_providers": len(groups),
    }


def format_weather(city: str, day: date, result: dict, *, yesterday_model: float | None) -> str:
    city = (city or "Город").replace("\n", " ").replace("\r", " ")[:65]
    lines = [f"🌤 Погода · {city} · {day.strftime('%d.%m.%Y')}",
             f"Днём (10:00–18:59): около {result['day_temp']:+.1f} °C"]
    if result["wind_max_ms"] is not None:
        lines.append(f"Ветер: до {result['wind_max_ms']:.0f} м/с (медиана по провайдерам)")
    if result["wet_votes"]:
        positive, total = result["wet_votes"]
        lines.append(f"Осадки: {positive} из {total} независимых провайдеров ожидают ≥0,5 мм за 10:00–18:59")
    if result["prob_max"] is not None:
        lines.append(f"Вероятность осадков: до {result['prob_max']:.0f}% (оценка Open-Meteo)")
    if yesterday_model is None:
        lines.append("Со вчера: архивная модельная оценка недоступна")
    else:
        delta = result["day_temp"] - yesterday_model
        if delta >= 1.5: comparison = f"теплее примерно на {delta:.0f} °C"
        elif delta <= -1.5: comparison = f"холоднее примерно на {abs(delta):.0f} °C"
        else: comparison = "примерно так же"
        lines.append(f"По сравнению со вчерашней модельной оценкой: {comparison}")
    if result["degraded"]:
        lines.append("⚠️ Нет независимого консенсуса: варианты Open-Meteo — один провайдер")
    if result["temp_spread"] >= 4:
        lines.append(f"⚠️ Разброс прогнозных оценок (модели/провайдеры): {result['temp_spread']:.1f} °C")
    lines.append("Модели/источники: " + ", ".join(result["source_names"]))
    if result["context_names"]:
        lines.append("Вне консенсуса (другая часть суток): " + ", ".join(result["context_names"]))
    lines.append("Прогноз и архивная модельная оценка; не измерения метеостанции.")
    return "\n".join(lines)


async def _get(client: httpx.AsyncClient, url: str, params: dict, headers: dict | None = None) -> dict:
    response = await client.get(url, params=params, headers=headers)
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError("WEATHER_INVALID_JSON")
    return payload


def _fingerprint(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


_provider_backoff: dict[tuple, float] = {}


def _prune_backoff(now: float) -> None:
    # No network credentials are stored as keys: only their fingerprints.
    for key, until in list(_provider_backoff.items()):
        if until <= now:
            _provider_backoff.pop(key, None)
    if len(_provider_backoff) > 128:
        for key in sorted(_provider_backoff, key=_provider_backoff.get)[:-128]:
            _provider_backoff.pop(key, None)


def _retry_seconds(error: httpx.HTTPStatusError) -> int:
    raw = error.response.headers.get("Retry-After", "").strip()
    try:
        seconds = float(raw)
    except ValueError:
        seconds = 0.0
        if raw:
            try:
                until = parsedate_to_datetime(raw)
                if until.tzinfo is None: until = until.replace(tzinfo=timezone.utc)
                seconds = (until - datetime.now(timezone.utc)).total_seconds()
            except (TypeError, ValueError, OverflowError):
                pass
    return int(max(60, min(3600, seconds if seconds > 0 else 300)))


async def _guarded_provider(key: tuple, work):
    _prune_backoff(clock.monotonic())
    if clock.monotonic() < _provider_backoff.get(key, 0):
        raise ValueError("WEATHER_PROVIDER_COOLDOWN")
    try:
        return await work()
    except httpx.HTTPStatusError as exc:
        seconds = _retry_seconds(exc) if exc.response.status_code in {429, 503} else 300
        _provider_backoff[key] = clock.monotonic() + seconds
        raise
    except (httpx.TimeoutException, httpx.NetworkError):
        _provider_backoff[key] = clock.monotonic() + 120
        raise


async def gather_weather(settings, now: datetime | None = None, client: httpx.AsyncClient | None = None, *, mode: str = "diagnostic", bmx_today: bool = False) -> str:
    tz = ZoneInfo(settings.family_timezone)
    now = now.astimezone(tz) if now is not None and now.tzinfo else (now.replace(tzinfo=tz) if now else datetime.now(tz))
    today, yesterday = now.date(), now.date() - timedelta(days=1)
    tomorrow = today + timedelta(days=1)
    lat, lon = round(settings.weather_latitude, 4), round(settings.weather_longitude, 4)
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("WEATHER_COORDINATES_INVALID")
    params = {"latitude": lat, "longitude": lon, "timezone": settings.family_timezone,
              "hourly": "temperature_2m,wind_speed_10m,precipitation,precipitation_probability,weather_code,cloud_cover",
              "wind_speed_unit": "ms", "forecast_days": 2}
    external_client = client is not None
    if client is None:
        client = httpx.AsyncClient(timeout=_CLIENT_TIMEOUT, follow_redirects=False, trust_env=False,
                                   headers={"User-Agent": "DomovoyHomeWeather/0.2"})
    async def do_yandex():
        query = "query($request:PointInput!){weatherByPoint(request:$request){forecast{days(limit:2){time summary{day{avgTemperature prec windSpeed}}}}}}"
        response = await client.post(_YANDEX, json={"query": query, "variables": {"request": {"lat": lat, "lon": lon}}},
                                     headers={"X-Yandex-Weather-Key": settings.weather_yandex_api_key.strip()})
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError("YANDEX_INVALID_JSON")
        return data
    try:
        jobs = [
            ("Open-Meteo (мульти-модель)", lambda: _get(client, _OPEN_METEO, params)),
            ("Open-Meteo GFS", lambda: _get(client, _OPEN_METEO, {**params, "models": "gfs_seamless"})),
        ]
        if settings.weather_met_user_agent.strip():
            jobs.append(("MET Norway", lambda: _get(client, _MET, {"lat": lat, "lon": lon},
                                               {"User-Agent": settings.weather_met_user_agent.strip()})))
        if settings.weather_yandex_api_key.strip():
            jobs.append(("Яндекс Погода", do_yandex))
        jobs.append(("Архив Open-Meteo", lambda: _get(client, _ARCHIVE, {
            "latitude": lat, "longitude": lon, "timezone": settings.family_timezone,
            "start_date": yesterday.isoformat(), "end_date": yesterday.isoformat(),
            "hourly": "temperature_2m"})))
        async def execute(name: str, factory):
            secret_identity = (settings.weather_met_user_agent if name == "MET Norway" else
                               settings.weather_yandex_api_key if name == "Яндекс Погода" else "")
            key = (name, lat, lon, _fingerprint(secret_identity))
            return await _guarded_provider(key, factory)
        # Factories are not invoked until cooldown check passes; no leaked coroutines.
        async with asyncio.timeout(_OVERALL_SECONDS):
            outcomes = await asyncio.gather(*(execute(name, factory) for name, factory in jobs),
                                            return_exceptions=True)
        sources = []
        future_sources = []
        yesterday_estimate = None
        for (name, _), outcome in zip(jobs, outcomes):
            if isinstance(outcome, asyncio.CancelledError):
                raise outcome
            if isinstance(outcome, BaseException) and not isinstance(outcome, Exception):
                raise outcome
            if isinstance(outcome, Exception):
                log.warning("WEATHER_PROVIDER_UNAVAILABLE source=%s error_type=%s", name, type(outcome).__name__)
                continue
            try:
                if name == "MET Norway":
                    parsed = parse_met(outcome, today, tz)
                    future = parse_met(outcome, tomorrow, tz)
                elif name == "Яндекс Погода":
                    parsed = parse_yandex(outcome, today, tz)
                    future = parse_yandex(outcome, tomorrow, tz)
                elif name == "Архив Open-Meteo":
                    yesterday_estimate = parse_yesterday_archive(outcome, yesterday, tz)
                    parsed = None
                    future = None
                else:
                    parsed = parse_open_meteo(outcome, today, tz, name)
                    future = parse_open_meteo(outcome, tomorrow, tz, name)
            except (TypeError, ValueError, KeyError, AttributeError):
                log.warning("WEATHER_PROVIDER_PARSE_FAILED source=%s", name)
                parsed = None
                future = None
            if parsed is not None:
                sources.append(parsed)
            if future is not None:
                future_sources.append(future)
        result = aggregate(sources)
        if mode == "diagnostic":
            return format_weather(settings.weather_city, today, result, yesterday_model=yesterday_estimate)
        future_result = aggregate(future_sources) if any(s.comparable_period for s in future_sources) else None
        from .weather_advice import format_family_weather
        from .weather_facts import WeatherFacts
        return format_family_weather(settings.weather_city, today, WeatherFacts.from_aggregate(result),
                                     yesterday_model=yesterday_estimate,
                                     tomorrow=WeatherFacts.from_aggregate(future_result) if future_result else None,
                                     mode=mode, bmx_today=bmx_today)
    finally:
        if not external_client:
            await client.aclose()


_cache_locks: dict[tuple, asyncio.Lock] = {}
_cache: dict[tuple, tuple[float, str]] = {}
_cache_failure: dict[tuple, float] = {}


def _prune_weather_maps(current_key: tuple, now: float) -> None:
    for key, deadline in list(_cache_failure.items()):
        if deadline <= now:
            _cache_failure.pop(key, None)
    # Do not evict a lock that is acquired or waiting to be acquired.
    # Do not delete idle locks: a task may have captured a reference before
    # entering async with, so eviction can create concurrent locks for one key.
    # A bounded set of configured family locations is expected.
    if len(_cache_failure) > 128:
        for key in sorted(_cache_failure, key=_cache_failure.get)[:-128]:
            _cache_failure.pop(key, None)


def weather_retry_remaining(settings, now: datetime | None = None) -> float:
    """Best-effort per-config cooldown for quiet scheduler behaviour."""
    tz = ZoneInfo(settings.family_timezone)
    day = (now or datetime.now(tz)).astimezone(tz).date()
    prefix = _weather_key(settings, day)
    # Keys include rendering mode and BMX context. Check either family variant;
    # reporting cooldown for all variants avoids redundant morning claims.
    now_mono = clock.monotonic()
    return max(0.0, max((_cache_failure.get(prefix + ("family", b), 0.0) - now_mono
                         for b in (False, True)), default=0.0))


def _weather_key(settings, day: date) -> tuple:
    return (settings.family_timezone, settings.weather_city, settings.weather_latitude,
            settings.weather_longitude, _fingerprint(settings.weather_met_user_agent),
            _fingerprint(settings.weather_yandex_api_key), day)


async def weather_text(settings, now: datetime | None = None, client: httpx.AsyncClient | None = None, *, mode: str = "family", bmx_today: bool = False) -> str:
    tz = ZoneInfo(settings.family_timezone)
    now = now or datetime.now(tz)
    if now.tzinfo is None: now = now.replace(tzinfo=tz)
    key = _weather_key(settings, now.astimezone(tz).date()) + (mode, bmx_today)
    _prune_weather_maps(key, clock.monotonic())
    # Separate lock per coordinates/credentials, no global lock held across HTTP.
    lock = _cache_locks.setdefault(key, asyncio.Lock())
    async with lock:
        current = clock.monotonic()
        cached = _cache.get(key)
        if cached and 0 <= current - cached[0] < 600:
            return cached[1]
        if current < _cache_failure.get(key, 0):
            raise ValueError("WEATHER_RETRY_AFTER_COOLDOWN")
        try:
            text = await gather_weather(settings, now, client=client, mode=mode, bmx_today=bmx_today)
        except Exception:
            _cache_failure[key] = clock.monotonic() + 300
            raise
        _cache[key] = (clock.monotonic(), text)
        _cache_failure.pop(key, None)
        # Keep cache bounded across days/locations.
        if len(_cache) > 64:
            # Keep the current entry while pruning oldest stored results.
            for old in sorted(_cache, key=lambda k: _cache[k][0])[:-32]:
                _cache.pop(old, None)
        return text


def weather_due(now: datetime, schedule: str, enabled: bool) -> bool:
    if not enabled or now.tzinfo is None:
        return False
    hour, minute = (int(x) for x in schedule.split(":"))
    start = datetime.combine(now.date(), time(hour, minute), tzinfo=now.tzinfo)
    deadline = min(start + timedelta(hours=3),
                   datetime.combine(now.date() + timedelta(days=1), time(0, 0), tzinfo=now.tzinfo))
    return start <= now < deadline
