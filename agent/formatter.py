"""Перетворення графіка на текст повідомлення Telegram (HTML)."""

from __future__ import annotations

from datetime import date, datetime
from html import escape

from .sources import MAYBE, OFF, ON, Snapshot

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
    lines.append("")
    lines.append(blocks["total"].format(off=duration(code.count(OFF)), on=duration(code.count(ON))))
    if MAYBE in code:
        lines.append(blocks["total_maybe"].format(maybe=duration(code.count(MAYBE))))
    return lines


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


def build_message(
    title: str,
    schedules: Schedules,
    snapshot: Snapshot,
    place: str,
    now: datetime,
    texts: dict,
    previous: Schedules | None = None,
    show_tomorrow_pending: bool = False,
) -> str:
    """`now` — локальний час; `previous` — що було надіслано раніше (для переліку змін)."""
    blocks = texts["blocks"]
    previous = previous or {}
    today = now.date()
    queues = list(dict.fromkeys(q for day in sorted(schedules) for q in schedules[day]))
    sections = [title]

    for queue in queues:
        lines = [blocks["queue"].format(place=escape(place), queue=escape(queue))]
        for day in sorted(schedules):
            code = schedules[day].get(queue)
            if code is None:
                continue
            header = blocks["today"] if day == today else blocks["tomorrow"]
            lines += ["", header.format(date=format_date(day))]
            lines += day_block(code, texts)
            old = previous.get(day, {}).get(queue)
            if old is not None:
                diff = diff_block(old, code, texts)
                if diff:
                    lines += ["", *diff]
        sections.append("\n".join(lines))

    if show_tomorrow_pending and all(day <= today for day in schedules):
        sections.append(blocks["tomorrow_pending"])

    source = f'<a href="{escape(snapshot.credit_url)}">{escape(snapshot.credit_name)}</a>'
    sections.append(texts["footer"]["text"].format(source=source, time=f"{now:%H:%M}"))
    return "\n\n".join(sections)
