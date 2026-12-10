"""Перетворення графіка на текст повідомлення Telegram (HTML)."""

from __future__ import annotations

from datetime import date, datetime
from html import escape

from .sources import MAYBE, OFF, ON, Snapshot
from .weather import Weather

WEEKDAYS = ("понеділок", "вівторок", "середа", "четвер", "п'ятниця", "субота", "неділя")
MONTHS = (
    "січня", "лютого", "березня", "квітня", "травня", "червня",
    "липня", "серпня", "вересня", "жовтня", "листопада", "грудня",
)

# {дата: {черга: рядок із 48 символів}}
Schedules = dict[date, dict[str, str]]


def format_date(day: date) -> str:
    return f"{WEEKDAYS[day.weekday()]}, {day.day} {MONTHS[day.month - 1]}"


def clock(slot: int) -> str:
    return f"{slot // 2:02d}:{slot % 2 * 30:02d}"


def duration(slots: int) -> str:
    hours, half = divmod(slots, 2)
    parts = []
    if hours:
        parts.append(f"{hours} год")
    if half:
        parts.append("30 хв")
    return " ".join(parts) or "0 год"


def runs(marks: list[str]) -> list[tuple[int, int, str]]:
    """Суцільні проміжки однакових позначок: (початок, кінець, позначка)."""
    result = []
    start = 0
    for index in range(1, len(marks) + 1):
        if index == len(marks) or marks[index] != marks[start]:
            result.append((start, index, marks[start]))
            start = index
    return result


def hours_words(slots: int) -> str:
    """«1 година», «3 години», «6 годин»; з половиною — коротко: «1 год 30 хв»."""
    hours, half = divmod(slots, 2)
    if half:
        return duration(slots)
    if hours % 10 == 1 and hours % 100 != 11:
        return f"{hours} година"
    if 2 <= hours % 10 <= 4 and not 12 <= hours % 100 <= 14:
        return f"{hours} години"
    return f"{hours} годин"


def day_block(code: str, texts: dict) -> list[str]:
    blocks = texts["blocks"]
    lines = []
    for start, end, mark in runs(list(code)):
        if mark == ON:
            continue
        template = blocks["off_line"] if mark == OFF else blocks["maybe_line"]
        lines.append(template.format(start=clock(start), end=clock(end), duration=duration(end - start)))
    if not lines:
        return [blocks["no_outages"]]
    if OFF in code:
        summary = blocks["total"].format(off=hours_words(code.count(OFF)))
    else:
        summary = blocks["only_maybe"]
    return [summary, blocks["card"].format(lines="\n".join(lines))]


def degrees(value: float) -> str:
    rounded = round(value)
    if rounded == 0:
        return "0°"
    return f"+{rounded}°" if rounded > 0 else f"−{-rounded}°"


def weather_text(template: str, weather: Weather) -> str:
    """Підставляє значення прогнозу в шаблон із messages.toml."""
    icon, description = weather.condition
    return template.format(
        icon=icon,
        description=description[:1].upper() + description[1:],
        minimum=degrees(weather.minimum),
        maximum=degrees(weather.maximum),
        morning=degrees(weather.morning),
        day=degrees(weather.day),
        evening=degrees(weather.evening),
        wind=round(weather.wind),
        precipitation=weather.precipitation,
        sunrise=weather.sunrise,
        sunset=weather.sunset,
    )


def diff_block(old: str, new: str, texts: dict) -> list[str]:
    changes = texts["changes"]
    marks = [after if before != after else "" for before, after in zip(old, new)]
    found: dict[str, list[str]] = {OFF: [], ON: [], MAYBE: []}
    for start, end, mark in runs(marks):
        if mark:
            found[mark].append(f"{clock(start)}–{clock(end)}")
    lines = [
        changes[key].format(intervals=", ".join(found[mark]))
        for mark, key in ((OFF, "added"), (ON, "removed"), (MAYBE, "maybe"))
        if found[mark]
    ]
    return [changes["header"], *lines] if lines else []


def links_line(snapshot: Snapshot, now: datetime, texts: dict, weather: Weather | None) -> str:
    footer = texts["footer"]
    source = f'<a href="{escape(snapshot.credit_url)}">{escape(snapshot.credit_name)}</a>'
    links = [source, footer["official"]]
    if weather is not None:
        links.append(texts["weather"]["credit"])
    return footer["text"].format(time=f"{now:%H:%M}", links=" · ".join(links))


def birthday_line(birthdays: list[str], texts: dict) -> str:
    return texts["birthday"]["text"].format(names=escape(", ".join(birthdays)))


def build_caption(
    title: str,
    schedules: Schedules,
    snapshot: Snapshot,
    now: datetime,
    texts: dict,
    previous: Schedules | None = None,
    weather: Weather | None = None,
    birthdays: list[str] | tuple = (),
) -> str:
    """Короткий підпис під картинкою: його видно у сповіщенні та можна скопіювати."""
    caption = texts["caption"]
    today = now.date()
    sections = [title] if title else []
    lines = []
    for day in sorted(schedules):
        if day < today:
            continue
        for queue, code in schedules[day].items():
            intervals = ", ".join(
                f"{clock(start)}–{clock(end)}" + ("?" if mark == MAYBE else "")
                for start, end, mark in runs(list(code))
                if mark != ON
            )
            label = caption["today"] if day == today else caption["tomorrow"]
            if len(schedules[day]) > 1:
                label = f"{label}, {escape(queue)}"
            lines.append(
                caption["outages"].format(day=label, intervals=intervals)
                if intervals
                else caption["no_outages"].format(day=label)
            )
            old = (previous or {}).get(day, {}).get(queue)
            if old is not None:
                lines += diff_block(old, code, texts)
    sections.append("\n".join(lines))
    if birthdays:
        sections.append(birthday_line(list(birthdays), texts))
    sections.append(links_line(snapshot, now, texts, weather))
    return "\n\n".join(sections)


def build_message(
    title: str,
    schedules: Schedules,
    snapshot: Snapshot,
    place: str,
    now: datetime,
    texts: dict,
    previous: Schedules | None = None,
    show_tomorrow_pending: bool = False,
    weather: Weather | None = None,
    birthdays: list[str] | tuple = (),
) -> str:
    """`now` — локальний час; `previous` — що було надіслано раніше (для переліку змін)."""
    blocks = texts["blocks"]
    previous = previous or {}
    today = now.date()
    queues = list(dict.fromkeys(q for day in sorted(schedules) for q in schedules[day]))
    sections = [title] if title else []

    if today in schedules:
        heading = format_date(today)
        sections.append(blocks["today"].format(date=heading[:1].upper() + heading[1:]))
    if weather is not None:
        card = weather_text(texts["weather"]["card"], weather)
        advice = texts.get("advice", {}).get(weather.advice)
        sections.append(f"{card}\n{advice}" if advice else card)

    for queue in queues:
        # Назву черги над графіком пишемо лише коли їх кілька; одна — внизу.
        if len(queues) > 1:
            sections.append(blocks["queue"].format(queue=escape(queue)))
        for day in sorted(schedules):
            code = schedules[day].get(queue)
            if code is None:
                continue
            lines = [] if day == today else [blocks["tomorrow"].format(date=format_date(day))]
            lines += day_block(code, texts)
            old = previous.get(day, {}).get(queue)
            if old is not None:
                diff = diff_block(old, code, texts)
                if diff:
                    lines += ["", *diff]
            sections.append("\n".join(lines))

    if show_tomorrow_pending and all(day <= today for day in schedules):
        sections.append(blocks["tomorrow_pending"])

    if birthdays:
        sections.append(birthday_line(list(birthdays), texts))

    details = [weather_text(texts["weather"]["details"], weather)] if weather is not None else []
    details.append(blocks["place"].format(place=escape(place), queues=escape(", ".join(queues))))
    sections.append("\n".join(details))

    sections.append(links_line(snapshot, now, texts, weather))
    return "\n\n".join(sections)
