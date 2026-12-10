"""Правила: коли перевіряти і що надсилати."""

from __future__ import annotations

import json
import time as time_module
from datetime import date, datetime, timedelta, timezone
from typing import Callable

from .config import Config
from .card import render_card
from .formatter import Schedules, birthday_line, build_caption, build_message, weather_text
from .sources import EMPTY_DAY, Snapshot, SourceError, fetch_schedule
from .state import State
from .telegram import Photo, ScheduleText, fits_caption
from .weather import Weather


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Agent:
    def __init__(
        self,
        config: Config,
        texts: dict,
        state: State,
        send: Callable[[str], list[int]],
        send_admin: Callable[[str], None],
        save: Callable[[State], None],
        edit: Callable[[list[int], str], bool],
        reply: Callable[[int, str], None],
        fetch: Callable[[Config, datetime], Snapshot] = fetch_schedule,
        now: Callable[[], datetime] = utc_now,
        sleep: Callable[[float], None] = time_module.sleep,
        log: Callable[[str], None] = print,
        weather: Callable[[date], Weather | None] = lambda _day: None,
        pin: Callable[[int], None] = lambda _id: None,
        unpin: Callable[[int], None] = lambda _id: None,
        birthdays: Callable[[date], list[str]] = lambda _day: [],
    ):
        self.config = config
        self.texts = texts
        self.state = state
        self.send = send
        self.send_admin = send_admin
        self.save = save
        self.edit = edit
        self.reply = reply
        self.fetch = fetch
        self.now = now
        self.sleep = sleep
        self.log = log
        self.weather = weather
        self.pin = pin
        self.unpin = unpin
        self.birthdays = birthdays
        # watch() вичерпав ліміт запуску, а робочий день ще триває.
        self.handoff = False

    # --- час ---

    def local_now(self) -> datetime:
        return self.now().astimezone(self.config.timezone)

    def is_work_day(self, day: date) -> bool:
        return day.isoweekday() in self.config.weekdays and day not in self.config.skip_dates

    def window(self, day: date) -> tuple[datetime, datetime]:
        zone = self.config.timezone
        return (
            datetime.combine(day, self.config.morning_time, zone),
            datetime.combine(day, self.config.end_time, zone),
        )

    # --- вибір даних ---

    def visible(self, snapshot: Snapshot, today: date) -> Schedules:
        """Що з отриманих даних варто показувати групі."""
        result: Schedules = {}
        days = [today]
        if self.config.include_tomorrow:
            days.append(today + timedelta(days=1))
        for day in days:
            queues = snapshot.days.get(day, {})
            if not all(q in queues for q in self.config.queues):
                continue
            chosen = {q: queues[q] for q in self.config.queues}
            # Порожнє «завтра» зазвичай означає «ще не опубліковано»,
            # хіба що раніше там уже були відключення, а тепер їх скасували.
            if day != today and not snapshot.published(day):
                before = self.state.sent.get(day.isoformat(), {})
                if not any(code != EMPTY_DAY for code in before.values()):
                    continue
            result[day] = chosen
        return result

    # --- дії ---

    def message(
        self,
        title: str,
        schedules: Schedules,
        snapshot: Snapshot,
        with_weather: bool = True,
        previous: Schedules | None = None,
        show_tomorrow_pending: bool = False,
    ) -> ScheduleText | Photo:
        now = self.local_now()
        weather = self.weather(now.date()) if with_weather else None
        birthdays = self.birthdays(now.date())
        if self.config.style == "photo":
            try:
                caption = build_caption(
                    title, schedules, snapshot, now, self.texts, previous, weather, birthdays
                )
                if fits_caption(caption):
                    image = render_card(
                        schedules,
                        now,
                        self.config.place,
                        self.texts,
                        weather=weather,
                        birthdays=birthdays,
                        banner=self.texts["card"]["updated"] if previous else "",
                        show_tomorrow_pending=show_tomorrow_pending,
                    )
                    return Photo(caption, image)
                self.log("Підпис задовгий для фото, надсилаю текстом")
            except Exception as error:  # графік важливіший за оформлення
                self.log(f"Не вдалося намалювати картку, надсилаю текстом: {type(error).__name__}: {error}")
        return ScheduleText(
            build_message(
                title,
                schedules,
                snapshot,
                self.config.place,
                now,
                self.texts,
                previous=previous,
                show_tomorrow_pending=show_tomorrow_pending,
                weather=weather,
                birthdays=birthdays,
            )
        )

    def refresh(self) -> bool:
        """Переоформлює сьогоднішнє повідомлення, не змінюючи графік у ньому.

        Нічого нового не надсилає. False — сьогоднішнього повідомлення немає або його не змінити.
        """
        today = self.local_now().date()
        if not self.state.message_ids or self.state.message_date != today.isoformat():
            return False
        schedules = {
            date.fromisoformat(day): queues
            for day, queues in self.state.sent.items()
            if day >= today.isoformat()
        }
        text = self.message(
            self.texts["titles"]["morning"],
            schedules,
            self.fetch(self.config, self.now()),
            show_tomorrow_pending=self.config.include_tomorrow,
        )
        edited = self.edit(self.state.message_ids, text)
        if edited:
            self.pin_today()
        return edited

    def remember(self, schedules: Schedules, today: date) -> None:
        for day, queues in schedules.items():
            self.state.sent[day.isoformat()] = queues
        self.state.sent = {k: v for k, v in self.state.sent.items() if k >= today.isoformat()}
        self.state.pending_signature = ""
        self.state.pending_count = 0

    def pin_today(self) -> None:
        """Закріплює сьогоднішнє повідомлення замість попереднього.

        Збій (наприклад, бракує прав) не заважає графіку; наступна перевірка спробує ще раз.
        """
        today = self.local_now().date().isoformat()
        if not self.config.pin or not self.state.message_ids or self.state.message_date != today:
            return
        new, old = self.state.message_ids[0], self.state.pinned_id
        if new == old:
            return
        try:
            self.pin(new)
        except Exception as error:
            self.log(f"Не вдалося закріпити повідомлення: {error}")
            return
        self.state.pinned_id = new
        self.save(self.state)
        if old:
            try:
                self.unpin(old)
            except Exception as error:  # старе могли вже видалити чи відкріпити
                self.log(f"Не вдалося відкріпити попереднє повідомлення: {error}")

    def warn_about_tomorrow(self) -> None:
        """Увечері раз на день попереджає про негоду на завтра.

        Прогнозу немає — наступна перевірка спробує ще раз.
        """
        now = self.local_now()
        today = now.date()
        if not self.config.warning_time or now.time() < self.config.warning_time:
            return
        if self.state.warning_date == today.isoformat():
            return
        try:
            weather = self.weather(today + timedelta(days=1))
            if weather is None:
                return
            template = self.texts["warning"].get(weather.warning)
            if template:
                self.send(weather_text(template, weather))
        except Exception as error:  # попередження не повинне заважати графіку
            self.log(f"Не вдалося попередити про погоду: {type(error).__name__}: {error}")
            return
        self.state.warning_date = today.isoformat()
        self.save(self.state)

    def greet(self) -> bool:
        """У неробочий день вітає іменинників окремим повідомленням, без графіка.

        У робочі дні привітання є в самому графіку. True — щойно привітали.
        """
        now = self.local_now()
        today = now.date()
        start, end = self.window(today)
        if self.is_work_day(today) or not start <= now < end:
            return False
        names = self.birthdays(today)
        if not names or self.state.birthday_date == today.isoformat():
            return False
        self.send(birthday_line(names, self.texts))
        self.state.birthday_date = today.isoformat()
        self.save(self.state)
        return True

    def send_full(self, snapshot: Snapshot, title_key: str) -> None:
        """Повний графік (ранковий або на вимогу)."""
        today = self.local_now().date()
        schedules = self.visible(snapshot, today)
        self.post(
            self.message(
                self.texts["titles"][title_key],
                schedules,
                snapshot,
                show_tomorrow_pending=self.config.include_tomorrow,
            ),
            today,
        )
        self.remember(schedules, today)

    def post(self, content: ScheduleText | Photo, today: date) -> None:
        """Надсилає повний графік і запам'ятовує, що саме редагувати далі."""
        self.state.message_ids = self.send(content)
        self.state.message_date = today.isoformat()

    def update_in_place(
        self, title: str, changed: Schedules, previous: Schedules, snapshot: Snapshot, today: date
    ) -> bool:
        """Режим "edit". Повертає True, якщо відредаговано, False — якщо надіслано нове."""
        # У повідомленні лишаються й дні без змін (зокрема ті, яких зараз немає в джерелі).
        schedules = {
            date.fromisoformat(day): queues
            for day, queues in self.state.sent.items()
            if day >= today.isoformat()
        } | changed
        text = self.message(
            title,
            schedules,
            snapshot,
            previous=previous,
            show_tomorrow_pending=self.config.include_tomorrow,
        )
        ids = self.state.message_ids
        if ids and self.state.message_date == today.isoformat() and self.edit(ids, text):
            return True
        self.post(text, today)
        return False

    def handle_failure(self, error: Exception) -> None:
        now = self.local_now()
        self.log(f"{now:%H:%M} Графік не отримано: {error}")
        today = now.date().isoformat()
        since = self.state.failing_since
        # Учорашній збій не рахується: відлік починається з сьогоднішнього ранку.
        if not since or datetime.fromisoformat(since).astimezone(self.config.timezone).date() != now.date():
            self.state.failing_since = now.isoformat()
        elif (
            self.config.notify_failures
            and self.state.failure_notified_date != today
            and now - datetime.fromisoformat(since) >= timedelta(minutes=self.config.notify_after_minutes)
        ):
            self.send_admin(self.texts["failure"]["text"])
            self.state.failure_notified_date = today
        self.save(self.state)

    def tick(self) -> str:
        """Одна перевірка. Повертає: outside, greeting, no_data, morning, update, pending, same."""
        now = self.local_now()
        today = now.date()
        start, end = self.window(today)
        if not self.is_work_day(today):
            return "greeting" if self.greet() else "outside"
        if not start <= now < end:
            return "outside"
        self.warn_about_tomorrow()

        try:
            snapshot = self.fetch(self.config, self.now())
        except SourceError as error:
            self.handle_failure(error)
            return "no_data"
        self.state.failing_since = ""

        if self.state.morning_date != today.isoformat():
            self.send_full(snapshot, "morning")
            self.state.morning_date = today.isoformat()
            self.save(self.state)
            self.pin_today()
            return "morning"

        current = self.visible(snapshot, today)
        changed = {
            day: queues
            for day, queues in current.items()
            if self.state.sent.get(day.isoformat()) != queues
        }
        if not changed:
            self.state.pending_signature = ""
            self.state.pending_count = 0
            self.save(self.state)
            self.pin_today()
            return "same"

        previous = {
            day: self.state.sent[day.isoformat()] for day in changed if day.isoformat() in self.state.sent
        }
        cleared = any(
            all(code == EMPTY_DAY for code in changed[day].values())
            and any(code != EMPTY_DAY for code in old.values())
            for day, old in previous.items()
        )
        risky = snapshot.is_fallback or cleared
        required = self.config.confirm_checks_risky if risky else self.config.confirm_checks

        signature = json.dumps({d.isoformat(): q for d, q in changed.items()}, sort_keys=True)
        if signature == self.state.pending_signature:
            self.state.pending_count += 1
        else:
            self.state.pending_signature = signature
            self.state.pending_count = 1
        if self.state.pending_count < required:
            self.log(f"{now:%H:%M} Зміна чекає підтвердження {self.state.pending_count}/{required}")
            self.save(self.state)
            return "pending"

        only_new_tomorrow = not previous and all(day > today for day in changed)
        title = self.texts["titles"]["tomorrow_new" if only_new_tomorrow else "update"]
        edited = False
        if self.config.update_mode == "edit":
            edited = self.update_in_place(title, changed, previous, snapshot, today)
        else:
            # У черг без змін день не повторюємо.
            shown = {
                day: {q: c for q, c in queues.items() if previous.get(day, {}).get(q) != c}
                for day, queues in changed.items()
            }
            self.send(self.message(title, shown, snapshot, with_weather=False, previous=previous))
        self.remember(changed, today)
        self.save(self.state)
        self.pin_today()
        # Після збереження: збій сповіщення не має повторювати оновлення.
        if edited and self.config.edit_notice:
            self.reply(self.state.message_ids[0], self.texts["notice"]["text"])
        return "update"

    def watch(self) -> bool:
        """Перевіряє з інтервалом до кінця робочого вікна або ліміту запуску.

        Повертає False, якщо були спроби, але жодна не отримала графік.
        """
        started = self.now()
        deadline = started + timedelta(minutes=self.config.max_runtime_minutes)
        interval = self.config.check_interval_minutes * 60
        attempts = successes = 0
        next_check = end = None
        self.handoff = False

        while self.now() < deadline:
            now = self.local_now()
            start, end = self.window(now.date())
            work_day = self.is_work_day(now.date())
            # У неробочий день чекати ранку варто лише заради іменинників.
            if now >= end or not (work_day or self.birthdays(now.date())):
                break
            if now < start:
                wait = (start - now).total_seconds()
                if wait > self.config.early_start_minutes * 60 or start >= deadline:
                    break
                self.log(f"Чекаю до {start:%H:%M}")
                self.sleep(wait)
                continue
            if not work_day:
                self.greet()
                break

            attempts += 1
            try:
                result = self.tick()
                self.log(f"{now:%H:%M} Перевірка: {result}")
                successes += result != "no_data"
            except Exception as error:  # один збій не повинен зупиняти спостереження
                self.log(f"{now:%H:%M} Помилка: {type(error).__name__}: {error}")

            # Перевірки вирівняні по сітці від ранкового часу: 08:00, 08:05, …
            # +1 с: пробудження на мить раніше не має давати подвійну перевірку.
            elapsed = (self.local_now() - start).total_seconds() + 1
            next_check = start + timedelta(seconds=(elapsed // interval + 1) * interval)
            if next_check >= min(end, deadline):
                break
            self.sleep(max((next_check - self.local_now()).total_seconds(), 0))

        self.handoff = next_check is not None and next_check < end
        self.log(f"Завершено: перевірок {attempts}, успішних {successes}")
        return successes > 0 or attempts == 0
