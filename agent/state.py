"""Пам'ять агента між запусками: що вже надіслано."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .config import ROOT

STATE_PATH = ROOT / "state" / "state.json"


@dataclass
class State:
    # Дата останнього ранкового повідомлення.
    morning_date: str = ""
    # {дата: {черга: код дня}} — те, що бачила група.
    sent: dict = field(default_factory=dict)
    # Повідомлення з повним графіком, яке можна редагувати, та його дата.
    message_ids: list = field(default_factory=list)
    message_date: str = ""
    # Повідомлення, яке агент закріпив у групі (0 — ще нічого).
    pinned_id: int = 0
    # День, коли вже перевірили погоду на завтра для попередження.
    warning_date: str = ""
    # День, коли вже привітали з днем народження окремим повідомленням (у неробочий день).
    birthday_date: str = ""
    # Зміна, яка чекає на підтвердження.
    pending_signature: str = ""
    pending_count: int = 0
    # Відстеження збоїв.
    failing_since: str = ""
    failure_notified_date: str = ""


def load_state(path: Path = STATE_PATH) -> State:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return State(**data)
    except FileNotFoundError:
        return State()
    except (ValueError, TypeError) as error:
        print(f"Файл стану пошкоджений, починаю заново: {error}")
        return State()


def save_state(state: State, path: Path = STATE_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(asdict(state), ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, path)
