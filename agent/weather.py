"""Погода на день з Open-Meteo (безкоштовно, без ключа, ліцензія CC BY 4.0)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from urllib.parse import urlencode

from .sources import http_get_json

API_URL = "https://api.open-meteo.com/v1/forecast"
# Години, температуру яких показуємо як «ранок», «день», «вечір».
MORNING_HOUR, DAY_HOUR, EVENING_HOUR = 8, 14, 20

# Коди WMO: (значок, опис).
CONDITIONS = {
    0: ("☀️", "ясно"),
    1: ("🌤", "переважно ясно"),
    2: ("⛅️", "мінлива хмарність"),
    3: ("☁️", "хмарно"),
    45: ("🌫", "туман"),
    48: ("🌫", "туман з памороззю"),
    51: ("🌦", "легка мряка"),
    53: ("🌦", "мряка"),
    55: ("🌧", "сильна мряка"),
    56: ("🌧", "крижана мряка"),
    57: ("🌧", "сильна крижана мряка"),
    61: ("🌦", "невеликий дощ"),
    63: ("🌧", "дощ"),
    65: ("🌧", "сильний дощ"),
    66: ("🌧", "крижаний дощ"),
    67: ("🌧", "сильний крижаний дощ"),
    71: ("🌨", "невеликий сніг"),
    73: ("🌨", "сніг"),
    75: ("❄️", "сильний сніг"),
    77: ("🌨", "снігова крупа"),
    80: ("🌦", "короткий дощ"),
    81: ("🌧", "злива"),
    82: ("🌧", "сильна злива"),
    85: ("🌨", "снігопад"),
    86: ("❄️", "сильний снігопад"),
    95: ("⛈", "гроза"),
    96: ("⛈", "гроза з градом"),
    99: ("⛈", "сильна гроза з градом"),
}


@dataclass(frozen=True)
class Weather:
    code: int
    minimum: float
    maximum: float
    morning: float
    day: float
    evening: float
    wind: float
    precipitation: int
    sunrise: str
    sunset: str

    @property
    def condition(self) -> tuple[str, str]:
        return CONDITIONS.get(self.code, ("🌡", "без опису"))


def parse_weather(payload: dict) -> Weather:
    daily, hourly = payload["daily"], payload["hourly"]["temperature_2m"]
    return Weather(
        code=int(daily["weather_code"][0]),
        minimum=float(daily["temperature_2m_min"][0]),
        maximum=float(daily["temperature_2m_max"][0]),
        morning=float(hourly[MORNING_HOUR]),
        day=float(hourly[DAY_HOUR]),
        evening=float(hourly[EVENING_HOUR]),
        wind=float(daily["wind_speed_10m_max"][0]),
        precipitation=int(daily["precipitation_probability_max"][0]),
        sunrise=daily["sunrise"][0][-5:],
        sunset=daily["sunset"][0][-5:],
    )


def fetch_weather(
    latitude: float, longitude: float, timezone: str, day: date, fetch=http_get_json, log=print
) -> Weather | None:
    """None, якщо прогноз недоступний: графік важливіший і має піти без нього."""
    query = urlencode(
        {
            "latitude": latitude,
            "longitude": longitude,
            "timezone": timezone,
            "start_date": day.isoformat(),
            "end_date": day.isoformat(),
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,"
            "precipitation_probability_max,wind_speed_10m_max,sunrise,sunset",
            "hourly": "temperature_2m",
            "wind_speed_unit": "ms",
        }
    )
    try:
        return parse_weather(fetch(f"{API_URL}?{query}"))
    except Exception as error:
        log(f"Погода недоступна: {type(error).__name__}: {error}")
        return None
