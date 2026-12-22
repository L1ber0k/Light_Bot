"""Тести без мережі: python -m unittest -v"""

import dataclasses
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest import mock

from agent import telegram
from agent.birthdays import birthdays_on, parse_birthdays
from agent.config import load_config, load_messages
from agent.formatter import build_message, diff_block, hours_words
from agent.weather import fetch_weather, parse_weather
from agent.runner import Agent
from agent.sources import (
    parse_svitlobot,
    EMPTY_DAY,
    Snapshot,
    SourceError,
    fetch_schedule,
    parse_gpv_voe,
    parse_wattlo,
)
from agent.state import State
from agent.telegram import split_message

# Тести не залежать від того, які черги та час вибрані в config.toml.
BASE = load_config()
CONFIG = dataclasses.replace(
    BASE,
    queues=("5.2",),
    weekdays=frozenset({1, 2, 3, 4, 5}),
    morning_time=datetime(2000, 1, 1, 8).time(),
    end_time=datetime(2000, 1, 1, 20).time(),
    check_interval_minutes=5,
    skip_dates=frozenset(),
    update_mode="new",
    edit_notice=False,
    pin=False,
    style="text",
    warning_time=None,
    confirm_checks=1,
    confirm_checks_risky=3,
    include_tomorrow=True,
    notify_failures=True,
    notify_after_minutes=30,
    early_start_minutes=150,
    max_runtime_minutes=330,
    sources=(
        dataclasses.replace(BASE.sources[0], type="gpv_voe", url="https://a", max_age_minutes=180),
        dataclasses.replace(BASE.sources[0], type="wattlo", url="https://b", max_age_minutes=90),
    ),
)
TEXTS = load_messages()
FRIDAY = date(2026, 11, 27)
SATURDAY = date(2026, 11, 28)


def day_code(*intervals):
    """Інтервали вимкнень у півгодинних слотах: (12, 16) = 06:00–08:00."""
    marks = ["0"] * 48
    for start, end in intervals:
        marks[start:end] = ["1"] * (end - start)
    return "".join(marks)


MORNING = day_code((12, 16), (24, 28))
CHANGED = day_code((12, 16), (26, 30))


def at(hour, minute=0, day=FRIDAY):
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=CONFIG.timezone)


def changed_line(key, intervals):
    return TEXTS["changes"][key].format(intervals=intervals)


def snapshot(today=MORNING, tomorrow=None, fallback=False, day=FRIDAY):
    days = {day: {"5.2": today}}
    if tomorrow is not None:
        days[day + timedelta(days=1)] = {"5.2": tomorrow}
    return Snapshot(days, at(8), "test", "https://example.com", fallback)


class Harness:
    def __init__(self, start=None, config=CONFIG):
        self.time = start or at(8)
        self.data = snapshot()
        self.sent, self.admin, self.edits, self.replies = [], [], [], []
        self.editable = True
        self.agent = Agent(
            config, TEXTS, State(), self.send, self.admin.append, lambda _s: None,
            self.edit, lambda *reply: self.replies.append(reply),
            fetch=self.fetch, now=lambda: self.time.astimezone(timezone.utc),
            sleep=self.sleep, log=lambda _m: None,
        )

    def send(self, text):
        self.sent.append(text)
        return [100 + len(self.sent)]

    def edit(self, ids, text):
        if self.editable:
            self.edits.append((ids, text))
        return self.editable

    def fetch(self, _config, _now):
        if isinstance(self.data, Exception):
            raise self.data
        return self.data

    def sleep(self, seconds):
        self.time += timedelta(seconds=seconds)

    def tick(self, minutes=5):
        result = self.agent.tick()
        self.time += timedelta(minutes=minutes)
        return result


class TickTests(unittest.TestCase):
    def test_morning_once_then_silent(self):
        h = Harness()
        self.assertEqual([h.tick(), h.tick()], ["morning", "same"])
        self.assertEqual(len(h.sent), 1)
        self.assertIn(
            TEXTS["blocks"]["off_line"].format(start="06:00", end="08:00", duration="2 год"), h.sent[0]
        )

    def test_silent_outside_window_and_on_weekend(self):
        for moment in (at(7, 59), at(20), at(10, day=SATURDAY)):
            h = Harness(moment)
            self.assertEqual(h.tick(), "outside")
            self.assertEqual(h.sent, [])

    def test_skip_date(self):
        h = Harness(config=dataclasses.replace(CONFIG, skip_dates=frozenset({FRIDAY})))
        self.assertEqual(h.tick(), "outside")

    def test_change_is_sent_once(self):
        h = Harness()
        h.tick()
        h.data = snapshot(CHANGED)
        self.assertEqual([h.tick(), h.tick()], ["update", "same"])
        self.assertIn(changed_line("added", "14:00–15:00"), h.sent[1])
        self.assertIn(changed_line("removed", "12:00–13:00"), h.sent[1])

    def test_new_tomorrow(self):
        h = Harness()
        h.data = snapshot(tomorrow=EMPTY_DAY)
        h.tick()
        self.assertIn(TEXTS["blocks"]["tomorrow_pending"], h.sent[0])
        h.data = snapshot(tomorrow=CHANGED)
        self.assertEqual(h.tick(), "update")
        self.assertIn(TEXTS["titles"]["tomorrow_new"], h.sent[1])
        self.assertNotIn(TEXTS["blocks"]["today"].format(date="П'ятниця, 27 листопада"), h.sent[1])

    def test_missing_tomorrow_is_not_a_change(self):
        h = Harness()
        h.data = snapshot(tomorrow=CHANGED)
        h.tick()
        h.data = snapshot()
        self.assertEqual(h.tick(), "same")

    def test_cancellation_needs_confirmation(self):
        h = Harness()
        h.tick()
        h.data = snapshot(EMPTY_DAY)
        self.assertEqual([h.tick(), h.tick(), h.tick()], ["pending", "pending", "update"])

    def test_fallback_glitch_is_ignored(self):
        h = Harness()
        h.tick()
        h.data = snapshot(CHANGED, fallback=True)
        self.assertEqual(h.tick(), "pending")
        h.data = snapshot()
        self.assertEqual(h.tick(), "same")
        self.assertEqual(len(h.sent), 1)

    def test_failed_send_is_retried(self):
        h = Harness()
        h.tick()
        h.data = snapshot(CHANGED)
        working = h.agent.send

        def broken(_text):
            raise RuntimeError("offline")

        h.agent.send = broken
        with self.assertRaises(RuntimeError):
            h.tick()
        h.agent.send = working
        self.assertEqual(h.tick(), "update")

    def test_failure_notice_once_a_day(self):
        h = Harness()
        h.data = SourceError("down")
        for _ in range(12):
            self.assertEqual(h.tick(), "no_data")
        self.assertEqual(len(h.admin), 1)
        self.assertEqual(h.sent, [])
        h.data = snapshot()
        self.assertEqual(h.tick(), "morning")


EDIT = dataclasses.replace(CONFIG, update_mode="edit")


class EditModeTests(unittest.TestCase):
    def test_change_edits_the_morning_message(self):
        h = Harness(config=EDIT)
        h.tick()
        h.data = snapshot(CHANGED)
        self.assertEqual([h.tick(), h.tick()], ["update", "same"])
        self.assertEqual((len(h.sent), len(h.edits), h.replies), (1, 1, []))
        ids, text = h.edits[0]
        self.assertEqual(ids, [101])
        self.assertIn(changed_line("added", "14:00–15:00"), text)

    def test_edit_keeps_days_missing_from_source(self):
        h = Harness(config=EDIT)
        h.data = snapshot(tomorrow=CHANGED)
        h.tick()
        h.data = snapshot(CHANGED)
        h.tick()
        tomorrow = TEXTS["blocks"]["tomorrow"].format(date="субота, 28 листопада")
        self.assertIn(tomorrow, h.edits[0][1])

    def test_new_tomorrow_is_added_to_the_same_message(self):
        h = Harness(config=EDIT)
        h.tick()
        h.data = snapshot(tomorrow=CHANGED)
        h.tick()
        text = h.edits[0][1]
        self.assertIn(TEXTS["blocks"]["today"].format(date="П'ятниця, 27 листопада"), text)
        self.assertIn(TEXTS["blocks"]["tomorrow"].format(date="субота, 28 листопада"), text)
        self.assertNotIn(TEXTS["blocks"]["tomorrow_pending"], text)

    def test_deleted_message_is_replaced_and_then_edited(self):
        h = Harness(config=EDIT)
        h.tick()
        h.editable = False
        h.data = snapshot(CHANGED)
        h.tick()
        self.assertEqual(len(h.sent), 2)
        h.editable = True
        h.data = snapshot()
        h.tick()
        self.assertEqual(h.edits[0][0], [102])

    def test_state_without_message_id_sends_once_then_edits(self):
        h = Harness(config=EDIT)
        h.tick()
        h.agent.state.message_ids = []
        h.data = snapshot(CHANGED)
        h.tick()
        h.data = snapshot()
        h.tick()
        self.assertEqual((len(h.sent), len(h.edits)), (2, 1))

    def test_each_morning_starts_a_new_message(self):
        h = Harness(config=EDIT)
        h.tick()
        monday = date(2026, 11, 30)
        h.time = at(8, day=monday)
        h.data = snapshot(day=monday)
        self.assertEqual(h.tick(), "morning")
        self.assertEqual((len(h.sent), h.edits), (2, []))

    def test_optional_notice_replies_to_edited_message(self):
        h = Harness(config=dataclasses.replace(EDIT, edit_notice=True))
        h.tick()
        h.data = snapshot(CHANGED)
        h.tick()
        self.assertEqual(h.replies, [(101, TEXTS["notice"]["text"])])


class TelegramEditTests(unittest.TestCase):
    def run_edit(self, error=None, ids=(5,)):
        calls = []

        def fake(_token, method, payload):
            calls.append((method, payload["message_id"]))
            if error:
                raise telegram.TelegramError(f"editMessageText: {error}")

        with mock.patch.object(telegram, "call", fake):
            return telegram.edit_message("t", "1", list(ids), "text"), calls

    def test_results(self):
        self.assertEqual(self.run_edit(), (True, [("editMessageText", 5)]))
        self.assertTrue(self.run_edit("Bad Request: message is not modified")[0])
        self.assertFalse(self.run_edit("Bad Request: message to edit not found")[0])
        self.assertEqual(self.run_edit(ids=(5, 6)), (False, []))
        with self.assertRaises(telegram.TelegramError):
            self.run_edit("мережа (URLError)")


class WatchTests(unittest.TestCase):
    def test_waits_for_morning_and_stops_at_runtime_limit(self):
        h = Harness(at(6, 17))
        self.assertTrue(h.agent.watch())
        self.assertEqual(len(h.sent), 1)
        self.assertLessEqual(h.time, at(6, 17) + timedelta(minutes=330))
        self.assertGreaterEqual(h.time, at(11, 40))

    def test_stops_at_end_of_window(self):
        h = Harness(at(19, 48))
        h.agent.watch()
        self.assertEqual(h.time, at(19, 55))

    def test_exits_immediately_when_too_early_or_weekend(self):
        for moment in (at(4), at(9, day=SATURDAY)):
            h = Harness(moment)
            self.assertTrue(h.agent.watch())
            self.assertEqual(h.time, moment)

    def test_reports_total_failure(self):
        h = Harness(at(19, 30))
        h.data = SourceError("down")
        self.assertFalse(h.agent.watch())

    def test_hands_off_when_runtime_ends_before_the_day(self):
        h = Harness(at(8))
        h.agent.watch()
        self.assertTrue(h.agent.handoff)

    def test_no_handoff_at_end_of_day_or_when_idle(self):
        for moment in (at(19, 48), at(21), at(4), at(9, day=SATURDAY)):
            h = Harness(moment)
            h.agent.watch()
            self.assertFalse(h.agent.handoff, moment)

    def test_whole_day_is_covered_by_chained_runs(self):
        h = Harness(at(7, 55))
        runs = 0
        while True:
            h.agent.watch()
            runs += 1
            if not h.agent.handoff:
                break
        self.assertEqual(runs, 3)
        self.assertEqual(h.time, at(19, 55))
        self.assertEqual(len(h.sent), 1)


def gpv_payload(hours):
    base = {str(n): "yes" for n in range(1, 25)}
    # 1795730400 — київська північ 27.11.2026
    return {"lastUpdated": at(8).timestamp(), "fact": {"data": {"1795730400": {"GPV5.2": base | hours}}}}


def wattlo_payload():
    return {
        "days": {"2026-11-27": {"5.2": MORNING}},
        "updatedAt": "2026-11-26T22:00:36Z",
        "checkedAt": "2026-11-27T05:55:00Z",
        "source": "a",
        "sources": [{"id": "a", "name": "origin", "url": "https://example.org/"}],
    }


def svitlobot_payload(queue="5.2", today=(8, 10), tomorrow=None):
    def slots(*hours):
        return None if hours == (None,) else [1 if h in hours else 0 for h in range(24)]

    return {
        "group": queue,
        "source_updated_at": "2026-11-26T22:00:00+02:00",
        "days": [
            {"date": "2026-11-27", "slots": slots(*today)},
            {"date": "2026-11-28", "slots": None if tomorrow is None else slots(*tomorrow)},
        ],
    }


class SourceTests(unittest.TestCase):
    def test_svitlobot_hours_and_unpublished_day(self):
        payload = svitlobot_payload(today=(8, 9))
        payload["days"][0]["slots"][12] = 2
        payload["days"][0]["slots"][13] = 3
        parsed = parse_svitlobot(payload)
        self.assertEqual(parsed.days[FRIDAY]["5.2"][16:20], "1111")
        self.assertEqual(parsed.days[FRIDAY]["5.2"][24:28], "1001")
        self.assertNotIn(SATURDAY, parsed.days)

    def test_svitlobot_bad_slot_is_error(self):
        payload = svitlobot_payload()
        payload["days"][0]["slots"][0] = 7
        with self.assertRaises(SourceError):
            parse_svitlobot(payload)

    def test_svitlobot_is_primary_and_not_a_fallback(self):
        config = dataclasses.replace(
            CONFIG,
            sources=(
                dataclasses.replace(CONFIG.sources[0], type="svitlobot", url="https://s/{queue}.json", max_age_minutes=4320),
                CONFIG.sources[0],
            ),
        )
        seen = []

        def fetch(url):
            seen.append(url)
            return svitlobot_payload()

        result = fetch_schedule(config, at(8), fetch, lambda _m: None)
        self.assertEqual(seen, ["https://s/5.2.json"])
        self.assertFalse(result.is_fallback)
        self.assertEqual(result.credit_name, "Світлобот")

    def test_mirror_without_any_outage_is_not_trusted(self):
        # Так виглядає дзеркало, коли сайт обленерго не віддав графік.
        empty = gpv_payload({})
        responses = {CONFIG.sources[0].url: empty, CONFIG.sources[1].url: empty}
        messages = []
        with self.assertRaises(SourceError):
            fetch_schedule(CONFIG, at(8), responses.__getitem__, messages.append)
        self.assertEqual(len(messages), 2)

    def test_gpv_half_hours_and_date(self):
        parsed = parse_gpv_voe(gpv_payload({"1": "no", "2": "first", "3": "second", "4": "msecond"}))
        self.assertEqual(parsed.days[FRIDAY]["5.2"][:8], "11100112")

    def test_gpv_accepts_iso_and_unix_time(self):
        for value in ("2026-11-27T06:00:00.262Z", at(8).timestamp()):
            parsed = parse_gpv_voe(gpv_payload({}) | {"lastUpdated": value})
            self.assertLess(abs(parsed.data_time - at(8)), timedelta(seconds=1))

    def test_gpv_time_without_zone_is_error(self):
        with self.assertRaises(SourceError):
            parse_gpv_voe(gpv_payload({}) | {"lastUpdated": "2026-11-27T06:00:00"})

    def test_gpv_unknown_value_is_error(self):
        with self.assertRaises(SourceError):
            parse_gpv_voe(gpv_payload({"1": "???"}))

    def test_wattlo(self):
        parsed = parse_wattlo(wattlo_payload())
        self.assertEqual(parsed.days[FRIDAY]["5.2"], MORNING)
        self.assertEqual(parsed.credit_name, "origin")

    def test_falls_back_when_primary_is_broken_or_stale(self):
        stale = gpv_payload({}) | {"lastUpdated": at(1).timestamp()}
        for primary in ({"nonsense": 1}, [], stale):
            responses = {CONFIG.sources[0].url: primary, CONFIG.sources[1].url: wattlo_payload()}
            result = fetch_schedule(CONFIG, at(8), responses.__getitem__, lambda _m: None)
            self.assertTrue(result.is_fallback)

    def test_all_sources_down(self):
        def fail(_url):
            raise OSError("no network")

        with self.assertRaises(SourceError):
            fetch_schedule(CONFIG, at(8), fail, lambda _m: None)


def weather_payload():
    return {
        "daily": {
            "weather_code": [71],
            "temperature_2m_min": [-3.8],
            "temperature_2m_max": [1.6],
            "wind_speed_10m_max": [2.6],
            "precipitation_probability_max": [30],
            "sunrise": ["2026-11-27T07:30"],
            "sunset": ["2026-11-27T16:10"],
        },
        "hourly": {"temperature_2m": [float(hour) for hour in range(24)]},
    }


WEATHER = parse_weather(weather_payload())


class WeatherTests(unittest.TestCase):
    def test_parse(self):
        self.assertEqual((WEATHER.morning, WEATHER.day, WEATHER.evening), (8, 14, 20))
        self.assertEqual((WEATHER.sunrise, WEATHER.sunset), ("07:30", "16:10"))

    def test_failure_gives_none(self):
        def offline(_url):
            raise OSError("no network")

        for fetch in (offline, lambda _url: {}):
            self.assertIsNone(fetch_weather(49, 28, "Europe/Kyiv", FRIDAY, fetch, lambda _m: None))


class RefreshTests(unittest.TestCase):
    def test_edits_todays_message_without_sending_or_changing_state(self):
        h = Harness(config=EDIT)
        h.tick()
        h.data = snapshot(CHANGED)
        before = dict(h.agent.state.sent)
        self.assertTrue(h.agent.refresh())
        self.assertEqual((len(h.sent), len(h.edits), h.replies), (1, 1, []))
        self.assertEqual(h.edits[0][0], [101])
        self.assertIn(
            TEXTS["blocks"]["off_line"].format(start="12:00", end="14:00", duration="2 год"),
            h.edits[0][1],
        )
        self.assertEqual(h.agent.state.sent, before)

    def test_nothing_to_refresh(self):
        h = Harness(config=EDIT)
        self.assertFalse(h.agent.refresh())
        h.tick()
        h.time = at(8, day=date(2026, 11, 30))
        self.assertFalse(h.agent.refresh())
        self.assertEqual(h.edits, [])


class FormatTests(unittest.TestCase):
    def test_half_hours_midnight_and_maybe(self):
        code = "22" + "0" * 43 + "111"
        text = build_message("T", {FRIDAY: {"5.2": code}}, snapshot(), "A<B", at(8), TEXTS)
        self.assertIn(
            TEXTS["blocks"]["off_line"].format(start="22:30", end="24:00", duration="1 год 30 хв"), text
        )
        self.assertIn(TEXTS["blocks"]["maybe_line"].format(start="00:00", end="01:00", duration="1 год"), text)
        self.assertIn("A&lt;B", text)
        self.assertIn("П'ятниця, 27 листопада", text)

    def test_hours_in_words(self):
        self.assertEqual(
            [hours_words(n) for n in (2, 4, 10, 22, 42, 3)],
            ["1 година", "2 години", "5 годин", "11 годин", "21 година", "1 год 30 хв"],
        )

    def test_weather_block_is_optional(self):
        plain = build_message("T", {FRIDAY: {"5.2": MORNING}}, snapshot(), "A", at(8), TEXTS)
        full = build_message(
            "T", {FRIDAY: {"5.2": MORNING}}, snapshot(), "A", at(8), TEXTS, weather=WEATHER
        )
        self.assertNotIn("°", plain)
        self.assertNotIn("open-meteo", plain)
        self.assertIn("−4°", full)
        self.assertIn("+2°", full)
        self.assertIn("open-meteo", full)

    def test_weather_advice(self):
        calm = dataclasses.replace(
            WEATHER, code=0, minimum=5, maximum=15, wind=2, precipitation=0
        )
        cases = {
            "": {},
            "rain": {"code": 63},
            "snow": {"code": 73, "minimum": -6, "maximum": -2},
            "ice": {"code": 66},
            "frost": {"minimum": -15, "maximum": -8},
            "heat": {"maximum": 33},
            "wind": {"wind": 14},
            "storm": {"code": 95},
        }
        for key, changes in cases.items():
            with self.subTest(key):
                self.assertEqual(dataclasses.replace(calm, **changes).advice, key)
        rainy = dataclasses.replace(calm, code=63)
        text = build_message("T", {FRIDAY: {"5.2": MORNING}}, snapshot(), "A", at(8), TEXTS, weather=rainy)
        self.assertIn(TEXTS["advice"]["rain"], text)

    def test_no_diff_for_equal_days(self):
        self.assertEqual(diff_block(MORNING, MORNING, TEXTS), [])

    def test_split_keeps_limit(self):
        chunks = split_message("\n\n".join(["x" * 30] * 20), limit=100)
        self.assertTrue(all(len(c) <= 100 for c in chunks))
        self.assertEqual("".join(chunks).count("x"), 600)


class PinTest(unittest.TestCase):
    def harness(self, fail=False):
        h = Harness(config=dataclasses.replace(CONFIG, pin=True))
        h.pinned, h.unpinned = [], []

        def pin(message_id):
            if fail:
                raise telegram.TelegramError("pinChatMessage: not enough rights")
            h.pinned.append(message_id)

        h.agent.pin, h.agent.unpin = pin, h.unpinned.append
        return h

    def test_morning_message_is_pinned_once_and_replaces_previous(self):
        h = self.harness()
        h.agent.state.pinned_id = 7
        h.agent.tick()
        h.time += timedelta(minutes=5)
        h.agent.tick()
        self.assertEqual((h.pinned, h.unpinned), ([101], [7]))

    def test_failed_pin_does_not_block_schedule(self):
        h = self.harness(fail=True)
        self.assertEqual(h.agent.tick(), "morning")
        self.assertEqual(len(h.sent), 1)
        self.assertEqual(h.agent.state.pinned_id, 0)

    def test_pin_can_be_disabled(self):
        h = self.harness()
        h.agent.config = dataclasses.replace(CONFIG, pin=False)
        h.agent.tick()
        self.assertEqual(h.pinned, [])


try:
    import PIL  # noqa: F401
except ImportError:
    PIL = None


class BirthdayTest(unittest.TestCase):
    def test_parse_and_match(self):
        errors = []
        people = parse_birthdays("Оля 27.11; Іван Петренко - 27.11.1990\nхтось\nЛео 29.02", errors.append)
        self.assertEqual(birthdays_on(people, FRIDAY), ["Оля", "Іван Петренко"])
        self.assertEqual(birthdays_on(people, date(2027, 2, 28)), ["Лео"])
        self.assertEqual(birthdays_on(people, date(2028, 2, 28)), [])
        self.assertEqual(len(errors), 1)
        self.assertNotIn("хтось", errors[0])

    def test_name_is_in_message_and_escaped(self):
        h = Harness()
        h.agent.birthdays = lambda _day: ["<Оля>"]
        h.agent.tick()
        self.assertIn("&lt;Оля&gt;", h.sent[0])


class WarningTest(unittest.TestCase):
    def harness(self, weather):
        h = Harness(config=dataclasses.replace(CONFIG, warning_time=datetime(2000, 1, 1, 19).time()))
        h.agent.weather = lambda day: weather if day == SATURDAY else None
        return h

    def test_sent_once_in_the_evening(self):
        h = self.harness(dataclasses.replace(WEATHER, code=95))
        h.agent.tick()
        self.assertEqual(len(h.sent), 1)
        h.time = at(19)
        h.agent.tick()
        h.time = at(19, 5)
        h.agent.tick()
        warnings = [text for text in h.sent if text == TEXTS["warning"]["storm"]]
        self.assertEqual(len(warnings), 1)

    def test_calm_weather_is_silent(self):
        calm = dataclasses.replace(WEATHER, code=0, minimum=5, maximum=15, wind=2, precipitation=0)
        h = self.harness(calm)
        h.time = at(19)
        h.agent.tick()
        self.assertEqual(len(h.sent), 1)
        self.assertEqual(h.agent.state.warning_date, FRIDAY.isoformat())


class PhotoTest(unittest.TestCase):
    @unittest.skipUnless(PIL, "немає Pillow")
    def test_schedule_is_sent_as_png_with_short_caption(self):
        h = Harness(config=dataclasses.replace(CONFIG, style="photo"))
        h.agent.weather = lambda _day: WEATHER
        h.agent.birthdays = lambda _day: ["Оля"]
        h.data = snapshot(tomorrow=CHANGED)
        h.agent.tick()
        photo = h.sent[0]
        self.assertIsInstance(photo, telegram.Photo)
        self.assertTrue(photo.image.startswith(b"\x89PNG"))
        self.assertIn("06:00–08:00", photo.caption)
        self.assertIn("Оля", photo.caption)
        self.assertTrue(telegram.fits_caption(photo.caption))

    def test_falls_back_to_text_when_drawing_fails(self):
        h = Harness(config=dataclasses.replace(CONFIG, style="photo"))
        with mock.patch("agent.runner.render_card", side_effect=OSError("немає шрифту")):
            h.agent.tick()
        self.assertIsInstance(h.sent[0], telegram.ScheduleText)

    def test_photo_edit_uploads_new_picture_and_keeps_buttons(self):
        photo = telegram.Photo("підпис", b"png")
        markup = telegram.keyboard([{"text": "a", "url": "https://example.com"}])
        with mock.patch.object(telegram, "call") as call:
            self.assertTrue(telegram.edit_message("t", "1", [5], photo, markup))
        _, method, payload, image = call.call_args.args
        self.assertEqual((method, image), ("editMessageMedia", b"png"))
        self.assertEqual(payload["reply_markup"], markup)
        body, content_type = telegram.multipart(payload, image)
        self.assertIn(b'name="photo"; filename=', body)
        self.assertIn("boundary=", content_type)

    def test_text_message_cannot_become_photo_edit(self):
        error = telegram.TelegramError("editMessageMedia: there is no media in the message to edit")
        with mock.patch.object(telegram, "call", side_effect=error):
            self.assertFalse(telegram.edit_message("t", "1", [5], telegram.Photo("c", b"png")))


class WeekendGreetingTest(unittest.TestCase):
    def harness(self, hour, names=("Оля",)):
        h = Harness(start=at(hour, day=SATURDAY))
        h.agent.birthdays = lambda _day: list(names)
        return h

    def test_greets_once_without_schedule(self):
        h = self.harness(9)
        self.assertEqual(h.agent.tick(), "greeting")
        self.assertEqual(h.agent.tick(), "outside")
        self.assertEqual(h.sent, [TEXTS["birthday"]["text"].format(names="Оля")])

    def test_watch_waits_for_morning(self):
        h = self.harness(7)
        self.assertTrue(h.agent.watch())
        self.assertEqual(len(h.sent), 1)
        self.assertEqual(h.time.hour, 8)
        self.assertFalse(h.agent.handoff)

    def test_quiet_weekend_without_birthdays(self):
        h = self.harness(7, names=())
        h.agent.watch()
        self.assertEqual(h.sent, [])
        self.assertEqual(h.time.hour, 7)


if __name__ == "__main__":
    unittest.main()
