"""Дні народження учасників.

Список лежить у секреті BIRTHDAYS (репозиторій відкритий, тому не в коді):
по одному на рядок або через «;», формат «Ім'я ДД.ММ».
"""

from __future__ import annotations

import calendar
import re
from datetime import date
from typing import Callable

ENTRY = re.compile(r"(.+?)[\s,:—-]+(\d{1,2})\.(\d{1,2})(?:\.\d{2,4})?")

People = list[tuple[str, int, int]]  # (ім'я, день, місяць)


def parse_birthdays(text: str, log: Callable[[str], None] = print) -> People:
    people = []
    entries = [entry.strip() for entry in re.split(r"[;\n]", text) if entry.strip()]
    for number, entry in enumerate(entries, 1):
        match = ENTRY.fullmatch(entry)
        if match:
            name, day, month = match[1].strip(), int(match[2]), int(match[3])
            try:
                date(2000, month, day)  # 2000 — високосний, тож 29.02 допустиме
            except ValueError:
                pass
            else:
                people.append((name, day, month))
                continue
        # Без самого запису: лог GitHub відкритий.
        log(f"BIRTHDAYS: запис №{number} не розпізнано (очікується «Ім'я ДД.ММ»)")
    return people


def birthdays_on(people: People, today: date) -> list[str]:
    """Хто святкує сьогодні. Народжених 29 лютого у звичайний рік вітаємо 28-го."""
    leap_substitute = today.month == 2 and today.day == 28 and not calendar.isleap(today.year)
    return [
        name
        for name, day, month in people
        if (day, month) == (today.day, today.month) or (leap_substitute and (day, month) == (29, 2))
    ]
