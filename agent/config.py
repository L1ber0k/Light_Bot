"""Читання config.toml, messages.toml та .env."""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass
from datetime import date, time
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
QUEUE_RE = re.compile(r"[1-6]\.[12]")
SOURCE_TYPES = ("svitlobot", "gpv_voe", "wattlo")
UPDATE_MODES = ("edit", "new")
STYLES = ("photo", "text")


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class SourceConfig:
    type: str
    url: str
    max_age_minutes: int


@dataclass(frozen=True)
class Config:
    place: str
    queues: tuple[str, ...]
    timezone: ZoneInfo
    weekdays: frozenset[int]
    morning_time: time
    end_time: time
    check_interval_minutes: int
    skip_dates: frozenset[date]
    update_mode: str
    edit_notice: bool
    pin: bool
    style: str
    # None — вечірнє попередження про негоду вимкнене.
    warning_time: time | None
    confirm_checks: int
    confirm_checks_risky: int
    include_tomorrow: bool
    notify_failures: bool
    notify_after_minutes: int
    early_start_minutes: int
    max_runtime_minutes: int
    sources: tuple[SourceConfig, ...]
    weather_enabled: bool
    latitude: float
    longitude: float


@dataclass(frozen=True)
class Secrets:
    token: str
    chat_id: str
    topic_id: int | None
    admin_chat_id: str


def _read_toml(path: Path) -> dict:
    try:
        # utf-8-sig: Блокнот Windows може додати BOM.
        return tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise ConfigError(f"Немає файлу {path.name}") from None
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"Помилка у {path.name}: {error}") from None


def _positive(value: object, name: str) -> int:
    if type(value) is not int or value < 1:
        raise ConfigError(f"{name} має бути цілим числом від 1")
    return value


def load_config(path: Path = ROOT / "config.toml") -> Config:
    raw = _read_toml(path)
    try:
        location, schedule = raw["location"], raw["schedule"]
        changes, failures, runner = raw["changes"], raw["failures"], raw["runner"]

        queues = tuple(location["queues"])
        if not queues or not all(isinstance(q, str) and QUEUE_RE.fullmatch(q) for q in queues):
            raise ConfigError('queues: очікуються підчерги в лапках від "1.1" до "6.2"')

        weekdays = frozenset(schedule["weekdays"])
        if not weekdays or not weekdays <= set(range(1, 8)):
            raise ConfigError("weekdays: числа від 1 (понеділок) до 7 (неділя)")

        morning = time.fromisoformat(schedule["morning_time"])
        end = time.fromisoformat(schedule["end_time"])
        if morning >= end:
            raise ConfigError("morning_time має бути раніше за end_time")

        update_mode = changes["update_mode"]
        if update_mode not in UPDATE_MODES:
            raise ConfigError('update_mode: очікується "edit" або "new"')

        style = raw.get("message", {}).get("style", "text")
        if style not in STYLES:
            raise ConfigError('style: очікується "photo" або "text"')

        warning = raw["weather"].get("warning_time", "")
        warning_time = time.fromisoformat(warning) if warning else None
        if warning_time and not morning <= warning_time < end:
            raise ConfigError("warning_time має бути між morning_time та end_time")

        sources = tuple(
            SourceConfig(s["type"], s["url"], _positive(s["max_age_minutes"], "max_age_minutes"))
            for s in raw["sources"]
        )
        if not sources:
            raise ConfigError("Потрібне хоча б одне джерело [[sources]]")
        for source in sources:
            if source.type not in SOURCE_TYPES:
                raise ConfigError(f"Невідомий тип джерела: {source.type}")
            if not source.url.startswith("https://"):
                raise ConfigError("Адреса джерела має починатися з https://")
            if source.type == "svitlobot" and "{queue}" not in source.url:
                raise ConfigError("Адреса svitlobot має містити {queue}")

        return Config(
            place=location["place"],
            queues=queues,
            timezone=ZoneInfo(schedule["timezone"]),
            weekdays=weekdays,
            morning_time=morning,
            end_time=end,
            check_interval_minutes=_positive(schedule["check_interval_minutes"], "check_interval_minutes"),
            skip_dates=frozenset(date.fromisoformat(d) for d in schedule.get("skip_dates", [])),
            update_mode=update_mode,
            edit_notice=bool(changes["edit_notice"]),
            pin=bool(changes.get("pin", False)),
            style=style,
            warning_time=warning_time,
            confirm_checks=_positive(changes["confirm_checks"], "confirm_checks"),
            confirm_checks_risky=_positive(changes["confirm_checks_risky"], "confirm_checks_risky"),
            include_tomorrow=bool(changes["include_tomorrow"]),
            notify_failures=bool(failures["notify"]),
            notify_after_minutes=_positive(failures["notify_after_minutes"], "notify_after_minutes"),
            early_start_minutes=_positive(runner["early_start_minutes"], "early_start_minutes"),
            max_runtime_minutes=_positive(runner["max_runtime_minutes"], "max_runtime_minutes"),
            sources=sources,
            weather_enabled=bool(raw["weather"]["enabled"]),
            latitude=float(raw["weather"]["latitude"]),
            longitude=float(raw["weather"]["longitude"]),
        )
    except KeyError as error:
        raise ConfigError(f"У {path.name} бракує поля {error}") from None
    except (TypeError, ValueError) as error:
        raise ConfigError(f"Неправильне значення у {path.name}: {error}") from None


def load_messages(path: Path = ROOT / "messages.toml") -> dict:
    return _read_toml(path)


def _read_env_file(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    values = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip("\"'")
    return values


def read_setting(name: str, path: Path = ROOT / ".env") -> str:
    """Значення зі змінних середовища або .env; "" — не задано."""
    return (os.environ.get(name) or _read_env_file(path).get(name, "")).strip()


def load_secrets(path: Path = ROOT / ".env", require_chat: bool = True) -> Secrets:
    """Змінні середовища мають пріоритет над .env."""
    file_values = _read_env_file(path)

    def get(name: str) -> str:
        return (os.environ.get(name) or file_values.get(name, "")).strip()

    token, chat_id, topic = get("TELEGRAM_BOT_TOKEN"), get("TELEGRAM_CHAT_ID"), get("TELEGRAM_TOPIC_ID")
    if not token:
        raise ConfigError("Не задано TELEGRAM_BOT_TOKEN (у .env або в секретах GitHub)")
    if require_chat and not chat_id:
        raise ConfigError("Не задано TELEGRAM_CHAT_ID (у .env або в секретах GitHub)")
    if topic and not topic.isdigit():
        raise ConfigError("TELEGRAM_TOPIC_ID має бути числом")
    return Secrets(token, chat_id, int(topic) if topic else None, get("TELEGRAM_ADMIN_CHAT_ID"))
