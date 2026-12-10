"""Графік картинкою в стилі «темне табло». Потрібна бібліотека Pillow."""

from __future__ import annotations

import io
from datetime import date, datetime
from pathlib import Path

from .formatter import Schedules, clock, degrees, format_date, runs
from .sources import MAYBE, OFF, ON
from .weather import Weather

WIDTH = 1080
MARGIN = 72
RIGHT = WIDTH - MARGIN

BACKGROUND = "#0c0c0c"
AMBER = "#ffb000"
DIM_AMBER = "#8a6410"
WHITE = "#ffffff"
GRAY = "#9a9a9a"
LINE = "#333333"

# (звичайний, жирний) моноширинні шрифти з кирилицею: Linux (GitHub), Windows, macOS.
FONTS = (
    (
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
    ),
    ("C:/Windows/Fonts/consola.ttf", "C:/Windows/Fonts/consolab.ttf"),
    ("/System/Library/Fonts/Menlo.ttc", "/System/Library/Fonts/Menlo.ttc"),
)


def find_fonts() -> tuple[str, str]:
    for regular, bold in FONTS:
        if Path(regular).exists() and Path(bold).exists():
            return regular, bold
    raise OSError("Не знайдено моноширинного шрифту")


def hours_number(slots: int) -> str:
    return f"{slots / 2:g}".replace(".", ",")


class Canvas:
    """Полотно, яке заповнюється згори вниз; `y` — поточна висота."""

    def __init__(self):
        from PIL import Image, ImageDraw, ImageFont

        self.truetype = ImageFont.truetype
        self.fonts = find_fonts()
        self.image = Image.new("RGB", (WIDTH, 4000), BACKGROUND)
        self.draw = ImageDraw.Draw(self.image)
        self.y = MARGIN

    def font(self, size: int, bold: bool = False):
        return self.truetype(self.fonts[bold], size)

    def text(self, x: int, text: str, size: int, color: str, bold: bool = False, anchor: str = "ls"):
        """`y` — базова лінія. Задовгий рядок зменшується, щоб вміститися."""
        room = RIGHT - x if anchor[0] == "l" else WIDTH - 2 * MARGIN
        font = self.font(size, bold)
        while size > 20 and self.draw.textlength(text, font=font) > room:
            size -= 2
            font = self.font(size, bold)
        self.draw.text((x, self.y), text, font=font, fill=color, anchor=anchor)

    def line(self):
        self.draw.rectangle((MARGIN, self.y, RIGHT, self.y + 2), fill=LINE)

    def png(self) -> bytes:
        buffer = io.BytesIO()
        self.image.crop((0, 0, WIDTH, self.y)).save(buffer, "PNG", optimize=True)
        return buffer.getvalue()


def draw_day(canvas: Canvas, code: str, texts: dict) -> None:
    card = texts["card"]
    outages = [run for run in runs(list(code)) if run[2] != ON]
    if not outages:
        canvas.y += 110
        canvas.text(MARGIN, card["no_outages"], 60, AMBER, bold=True)
        canvas.y += 60
    else:
        columns = (MARGIN, 500)
        canvas.y += 60
        canvas.text(columns[0], card["column_off"], 36, GRAY)
        canvas.text(columns[1], card["column_on"], 36, GRAY)
        canvas.text(RIGHT, card["column_hours"], 36, GRAY, anchor="rs")
        canvas.y += 24
        canvas.line()
        for start, end, mark in outages:
            color = AMBER if mark == OFF else DIM_AMBER
            hours = hours_number(end - start) + ("?" if mark == MAYBE else "")
            canvas.y += 112
            canvas.text(columns[0], clock(start), 84, color)
            canvas.text(columns[1], clock(end), 84, color)
            canvas.text(RIGHT, hours, 84, color, anchor="rs")
            canvas.y += 40
            canvas.line()
        canvas.y += 74
        canvas.text(MARGIN, card["total"], 50, WHITE)
        total = card["total_hours"].format(hours=hours_number(code.count(OFF)))
        canvas.text(RIGHT, total, 50, WHITE, bold=True, anchor="rs")
        if MAYBE in code:
            canvas.y += 56
            canvas.text(MARGIN, card["maybe_legend"], 34, DIM_AMBER)
        canvas.y += 12

    # Шкала доби: жовте — світло є.
    canvas.y += 40
    step = (WIDTH - 2 * MARGIN) / len(code)
    colors = {ON: AMBER, OFF: LINE, MAYBE: DIM_AMBER}
    for start, end, mark in runs(list(code)):
        canvas.draw.rectangle(
            (MARGIN + start * step, canvas.y, MARGIN + end * step - 6, canvas.y + 100), fill=colors[mark]
        )
    canvas.y += 152
    for hour, anchor in ((0, "ls"), (6, "ms"), (12, "ms"), (18, "ms"), (24, "rs")):
        canvas.text(int(MARGIN + hour * 2 * step), str(hour), 36, GRAY, anchor=anchor)
    canvas.y += 36


def render_card(
    schedules: Schedules,
    now: datetime,
    place: str,
    texts: dict,
    weather: Weather | None = None,
    birthdays: tuple[str, ...] | list[str] = (),
    banner: str = "",
    show_tomorrow_pending: bool = False,
) -> bytes:
    """PNG із графіком на сьогодні та (якщо є) на завтра."""
    card = texts["card"]
    today: date = now.date()
    queues = list(dict.fromkeys(q for day in sorted(schedules) for q in schedules[day]))
    canvas = Canvas()

    if banner:
        canvas.y += 36
        canvas.text(MARGIN, banner, 38, WHITE, bold=True)
        canvas.y += 28
    canvas.y += 64
    weekday = format_date(today).split(",")[0].upper()
    canvas.text(MARGIN, f"{weekday} {today:%d.%m}", 70, AMBER, bold=True)
    canvas.y += 66
    place_line = card["place"].format(place=place, queues=", ".join(queues))
    canvas.text(MARGIN, place_line.upper(), 38, GRAY)
    canvas.y += 48
    canvas.line()

    if weather is not None:
        _, description = weather.condition
        canvas.y += 124
        temperature = degrees(weather.maximum)
        canvas.text(MARGIN, temperature, 104, WHITE, bold=True)
        x = MARGIN + int(canvas.draw.textlength(temperature, font=canvas.font(104, True))) + 48
        canvas.y -= 46
        line = card["weather"].format(description=description, minimum=degrees(weather.minimum))
        canvas.text(x, line.upper(), 40, WHITE)
        canvas.y += 54
        advice = card["advice"].get(weather.advice) or card["wind"].format(wind=round(weather.wind))
        canvas.text(x, advice.upper(), 36, GRAY)
        canvas.y += 46
        canvas.line()

    days = [day for day in sorted(schedules) if day >= today]
    for day in days:
        for queue in queues:
            code = schedules[day].get(queue)
            if code is None:
                continue
            heading = []
            if day != today:
                weekday = format_date(day).split(",")[0]
                heading.append(card["tomorrow"].format(weekday=weekday, date=f"{day:%d.%m}"))
            if len(queues) > 1:
                heading.append(card["queue"].format(queue=queue))
            if heading:
                canvas.y += 90
                canvas.text(MARGIN, " · ".join(heading).upper(), 48, AMBER, bold=True)
                canvas.y += 12
            draw_day(canvas, code, texts)

    if show_tomorrow_pending and all(day <= today for day in days):
        canvas.y += 62
        canvas.text(MARGIN, card["tomorrow_pending"].upper(), 32, GRAY)
        canvas.y += 12

    if birthdays:
        canvas.y += 40
        canvas.line()
        canvas.y += 76
        canvas.text(WIDTH // 2, card["birthday"].upper(), 38, GRAY, anchor="ms")
        for name in birthdays:
            canvas.y += 72
            canvas.text(WIDTH // 2, name.upper(), 56, AMBER, bold=True, anchor="ms")
        canvas.y += 16

    canvas.y += MARGIN
    return canvas.png()
