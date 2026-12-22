"""Отримання графіків із джерел та зведення їх до одного формату.

День однієї черги — рядок із 48 символів (по пів години від 00:00):
"0" світло є, "1" вимкнено, "2" можливе відключення.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from .config import Config, SourceConfig

ON, OFF, MAYBE = "0", "1", "2"
EMPTY_DAY = ON * 48
USER_AGENT = "svitlo-agent/1.0"
MAX_BYTES = 2_000_000

# Година у форматі gpv-voe → дві половини.
GPV_HOURS = {
    "yes": ON + ON,
    "no": OFF + OFF,
    "first": OFF + ON,
    "second": ON + OFF,
    "maybe": MAYBE + MAYBE,
    "mfirst": MAYBE + OFF,
    "msecond": OFF + MAYBE,
}

Days = dict[date, dict[str, str]]


class SourceError(Exception):
    pass


@dataclass(frozen=True)
class Snapshot:
    days: Days
    data_time: datetime
    credit_name: str
    credit_url: str
    is_fallback: bool = False

    def published(self, day: date) -> bool:
        """Чи є на цю дату відключення хоча б в одній черзі області."""
        return any(code != EMPTY_DAY for code in self.days.get(day, {}).values())


def parse_time(value: object) -> datetime:
    """Unix-секунди або ISO-рядок із часовим поясом (джерело вживало обидва формати)."""
    if isinstance(value, str):
        moment = datetime.fromisoformat(value)
        if moment.tzinfo is None:
            raise SourceError("час без часового поясу")
        return moment
    return datetime.fromtimestamp(value, timezone.utc)


def parse_gpv_voe(payload: dict) -> Snapshot:
    status = payload.get("lastUpdateStatus") or {}
    if status.get("ok") is False:
        raise SourceError("джерело повідомляє про помилку свого парсера")
    days: Days = {}
    for key, queues in payload["fact"]["data"].items():
        # Ключ — київська північ; +12 годин дає потрібну дату при будь-якому зсуві.
        day = datetime.fromtimestamp(int(key) + 12 * 3600, timezone.utc).date()
        parsed = {}
        for name, hours in queues.items():
            try:
                code = "".join(GPV_HOURS[hours[str(hour)]] for hour in range(1, 25))
            except KeyError as error:
                raise SourceError(f"незнайоме значення або пропущена година: {error}") from None
            parsed[name.removeprefix("GPV")] = code
        days[day] = parsed
    return Snapshot(
        days=days,
        data_time=parse_time(payload["lastUpdated"]),
        credit_name="gpv-voe-vinnytsia",
        credit_url="https://github.com/vn-progr/gpv-voe-vinnytsia",
    )


def parse_wattlo(payload: dict) -> Snapshot:
    days: Days = {}
    for key, queues in payload["days"].items():
        for code in queues.values():
            if not isinstance(code, str) or not re.fullmatch(r"[012]{48}", code):
                raise SourceError("неправильний формат дня")
        days[date.fromisoformat(key)] = dict(queues)
    # Умови первинних джерел вимагають активного посилання на них.
    origin = next((s for s in payload.get("sources", []) if s.get("id") == payload.get("source")), {})
    checked = payload.get("checkedAt") or payload["updatedAt"]
    return Snapshot(
        days=days,
        data_time=datetime.fromisoformat(checked),
        credit_name=origin.get("name", "wattlo-data"),
        credit_url=origin.get("url", "https://github.com/termit-uanic/wattlo-data"),
    )


# Година у форматі Світлобота (0 є, 1 немає, 2 немає перші 30 хв, 3 немає другі 30 хв).
SVITLOBOT_HOURS = {0: ON + ON, 1: OFF + OFF, 2: OFF + ON, 3: ON + OFF}


def parse_svitlobot(payload: dict) -> Snapshot:
    """Файл однієї черги. День із `null` — графік ще не опубліковано, його пропускаємо."""
    queue = payload["group"]
    days: Days = {}
    for entry in payload["days"]:
        slots = entry["slots"]
        if slots is None:
            continue
        if len(slots) != 24 or any(slot not in SVITLOBOT_HOURS for slot in slots):
            raise SourceError("неправильний формат дня")
        days[date.fromisoformat(entry["date"])] = {queue: "".join(SVITLOBOT_HOURS[s] for s in slots)}
    return Snapshot(
        days=days,
        data_time=parse_time(payload["source_updated_at"]),
        credit_name="Світлобот",
        credit_url="https://svitlobot.in.ua",
    )


PARSERS = {"svitlobot": parse_svitlobot, "gpv_voe": parse_gpv_voe, "wattlo": parse_wattlo}


def http_get_json(url: str) -> dict:
    separator = "&" if "?" in url else "?"
    stamp = int(datetime.now(timezone.utc).timestamp())
    request = urllib.request.Request(
        f"{url}{separator}t={stamp}",
        headers={"User-Agent": USER_AGENT, "Cache-Control": "no-cache"},
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        body = response.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise SourceError("відповідь завелика")
    return json.loads(body)


def load_source(source: SourceConfig, config: Config, fetch=http_get_json) -> Snapshot:
    parse = PARSERS[source.type]
    if source.type != "svitlobot":
        return parse(fetch(source.url))
    # Світлобот віддає окремий файл для кожної черги.
    parts = [parse(fetch(source.url.format(queue=queue))) for queue in config.queues]
    days: Days = {}
    for part in parts:
        for day, queues in part.days.items():
            days.setdefault(day, {}).update(queues)
    return Snapshot(days, min(p.data_time for p in parts), parts[0].credit_name, parts[0].credit_url)


def read_source(source: SourceConfig, config: Config, now: datetime, fetch=http_get_json) -> Snapshot:
    try:
        snapshot = load_source(source, config, fetch)
        age = now - snapshot.data_time
        if age > timedelta(minutes=source.max_age_minutes):
            raise SourceError(f"дані застаріли ({int(age.total_seconds() // 60)} хв)")
    except SourceError:
        raise
    except (urllib.error.URLError, OSError) as error:
        raise SourceError(f"мережа: {error}") from None
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as error:
        raise SourceError(f"неочікуваний формат: {type(error).__name__}: {error}") from None

    today = now.astimezone(config.timezone).date()
    missing = [q for q in config.queues if q not in snapshot.days.get(today, {})]
    if missing:
        raise SourceError(f"немає графіка на {today} для черг: {', '.join(missing)}")
    # Дзеркала сайту обленерго без відключень у жодній черзі області зазвичай значить, що
    # сайт не віддав графік (так було 22.12.2026), а не що світло буде весь день.
    if source.type != "svitlobot" and not snapshot.published(today):
        raise SourceError(f"у джерелі немає жодного відключення на {today}, графік схоже не опубліковано")
    return snapshot


def fetch_schedule(config: Config, now: datetime, fetch=http_get_json, log=print) -> Snapshot:
    """Перше робоче джерело зі списку."""
    for index, source in enumerate(config.sources):
        try:
            snapshot = read_source(source, config, now, fetch)
        except SourceError as error:
            log(f"Джерело {source.type}: {error}")
            continue
        return Snapshot(
            snapshot.days, snapshot.data_time, snapshot.credit_name, snapshot.credit_url, index > 0
        )
    raise SourceError("жодне джерело не дало актуального графіка")
