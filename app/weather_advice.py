"""Human-readable weather, derived from verified weather facts only.

Never infers precipitation type from temperature or changes any agenda event.
"""
from __future__ import annotations
from datetime import date, timedelta
from .weather_facts import WeatherFacts


def _temperature(value: float) -> str:
    return f"{round(value):+d} °C".replace("+0 ", "0 ")


def _comparison(delta: float) -> str:
    size = abs(delta)
    if size < 1.5:
        return "примерно как вчера"
    verb = "теплее" if delta > 0 else "холоднее"
    if size < 4:
        return f"немного {verb}, примерно на {size:.0f} °C"
    if size < 7:
        return f"заметно {verb}, примерно на {size:.0f} °C"
    return f"резко {verb}, примерно на {size:.0f} °C"


def _precip(result: WeatherFacts) -> str:
    votes = result.wet_votes
    if not votes or votes[0] == 0:
        return ""
    if votes[0] * 2 < votes[1]:
        return ""
    kind = result.precip_kind
    return {"rain": "Возможен дождь.", "snow": "Возможен снег.",
            "sleet": "Возможны смешанные осадки.", "unknown": "Возможны осадки."}.get(kind, "Возможны осадки.")


def _sky(facts: WeatherFacts) -> tuple[str, str]:
    """Icon from documented codes or observed cloud fraction, never temperature guesses."""
    if _precip(facts):
        return {'rain': ('🌧️', 'дождливо'), 'snow': ('🌨️', 'снежно'),
                'sleet': ('🌨️', 'смешанные осадки'), 'unknown': ('🌦️', 'осадки')}.get(
                    facts.precip_kind, ('🌦️', 'осадки'))
    code = facts.sky_code
    if code in {95, 96, 99}: return '⛈️', 'возможна гроза'
    if code in {45, 48}: return '🌫️', 'туманно'
    if code in {0, 1}: return '☀️', 'ясно'
    if code == 2: return '🌤️', 'переменная облачность'
    if code == 3: return '☁️', 'пасмурно'
    cloud = facts.cloud_cover
    if cloud is not None:
        if cloud < 20: return '☀️', 'ясно'
        if cloud < 70: return '🌤️', 'переменная облачность'
        return '☁️', 'пасмурно'
    return '🌤️', 'прогноз'


def _assessment(facts: WeatherFacts) -> str:
    """Deterministic assessment; uncertainty must not become false reassurance."""
    if facts.sky_code in {95, 96, 99}: return 'Грозовая погода: лучше избегать открытых площадок.'
    wet = _precip(facts)
    if wet: return 'Погода может быть неустойчивой из-за осадков.'
    if facts.wind_max_ms is not None and facts.wind_max_ms >= 10:
        return 'Ветрено: на улице будет менее комфортно.'
    if not facts.degraded and facts.wind_max_ms is not None and facts.wind_max_ms < 5 and facts.wet_votes is not None and facts.wet_votes[0] == 0:
        return 'Погода спокойная, без существенных осадков по доступному прогнозу.'
    return ''


def format_family_weather(city: str, today: date, current: WeatherFacts, *, yesterday_model: float | None,
                          tomorrow: WeatherFacts | None = None, mode: str = "family", bmx_today: bool = False) -> str:
    if mode not in {"family", "tomorrow"}:
        raise ValueError("WEATHER_MODE_UNSUPPORTED")
    city = (city or "Город").replace("\r", " ").replace("\n", " ")[:65]
    if mode == "tomorrow":
        if tomorrow is None:
            return "🌤 Прогноз на завтра пока недоступен."
        chosen = tomorrow
        label = f"Завтра, {(today + timedelta(days=1)).strftime('%d.%m.%Y')}"
    else:
        chosen = current
        label = f"Сегодня, {today.strftime('%d.%m.%Y')}"
    icon, state = _sky(chosen)
    msg = [f"{icon} {city}. {label}: около {_temperature(chosen.day_temp)}, {state}." ]
    if mode == "family" and yesterday_model is not None:
        msg.append(_comparison(current.day_temp - yesterday_model)[:1].upper() + _comparison(current.day_temp - yesterday_model)[1:] + ".")
    wet = _precip(chosen)
    if wet:
        msg.append(wet)
    if mode == "family" and tomorrow is not None:
        delta = tomorrow.day_temp - current.day_temp
        precipitation_changes = bool(_precip(tomorrow)) != bool(_precip(current))
        if abs(delta) >= 5 or precipitation_changes:
            advice = f"Завтра около {_temperature(tomorrow.day_temp)}"
            if abs(delta) >= 5:
                advice += " — ощутимо холоднее." if delta < 0 else " — ощутимо теплее."
            else: advice += "."
            if precipitation_changes and _precip(tomorrow):
                advice += " " + _precip(tomorrow)
            msg.append(advice)
    summary = _assessment(chosen)
    if summary: msg.append(summary)
    if wet and chosen.precip_kind in {'rain','sleet','unknown'}:
        msg.append("На улице может пригодиться зонт или дождевик.")
    if chosen.day_temp <= 5 or (mode == 'family' and yesterday_model is not None and current.day_temp - yesterday_model <= -4):
        msg.append("Одевайтесь теплее.")
    if bmx_today:
        bad = bool(wet) or chosen.day_temp <= 0
        if bad:
            msg.append("Если запланирован BMX, проверьте место занятия: при непогоде тренировка может быть в крытом модуле.")
    return " ".join(msg)[:950]
