"""Командний рядок: python -m agent <команда>."""

from __future__ import annotations

import argparse
import os
import sys
from functools import partial

from . import telegram
from .birthdays import birthdays_on, parse_birthdays
from .config import ROOT, ConfigError, load_config, load_messages, load_secrets, read_setting
from .runner import Agent
from .sources import SourceError
from .state import State, load_state, save_state
from .weather import fetch_weather

COMMANDS = {
    "preview": "показати повідомлення в консолі (нічого не надсилає)",
    "check": "одна перевірка за правилами розкладу",
    "watch": "перевіряти з інтервалом до кінця робочого вікна",
    "send-now": "надіслати поточний графік негайно",
    "refresh": "переоформити сьогоднішнє повідомлення (редагує, нового не надсилає)",
    "ping": "надіслати тестове повідомлення",
    "chat-id": "показати ID чатів, які бачить бот",
}


def run(command: str, dry_run: bool) -> int:
    if command == "chat-id":
        secrets = load_secrets(require_chat=False)
        chats = telegram.list_chats(secrets.token)
        if not chats:
            print("Чатів не знайдено. Напишіть у групі /start@імʼя_бота і повторіть.")
        for chat_id, title, topic in chats:
            print(f"{chat_id}  {title}" + (f"  (тема {topic})" if topic else ""))
        return 0

    config = load_config()
    texts = load_messages()
    offline = dry_run or command == "preview"

    if offline:
        def send(content) -> list[int]:
            if isinstance(content, telegram.Photo):
                path = ROOT / "state" / "card.png"
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(content.image)
                print(f"(картинка збережена: {path})")
                content = content.caption
            print(f"\n----- повідомлення -----\n{content}\n------------------------\n")
            return []

        def edit(_ids: list[int], text: str) -> bool:
            print("(редагування наявного повідомлення)")
            send(text)
            return True

        def reply(_message_id: int, text: str) -> None:
            send(text)

        def pin(_message_id: int) -> None:
            pass

        unpin = pin
        send_admin = send
        state = State() if command == "preview" else load_state()
        save = lambda _state: None
    else:
        secrets = load_secrets()

        markup = telegram.keyboard(texts.get("buttons"))

        def send(content) -> list[int]:
            if isinstance(content, telegram.Photo):
                return telegram.send_photo(
                    secrets.token, secrets.chat_id, content, secrets.topic_id, markup
                )
            buttons = markup if isinstance(content, telegram.ScheduleText) else None
            return telegram.send_message(
                secrets.token, secrets.chat_id, content, secrets.topic_id, markup=buttons
            )

        def edit(ids: list[int], content) -> bool:
            return telegram.edit_message(secrets.token, secrets.chat_id, ids, content, markup)

        def reply(message_id: int, text: str) -> None:
            telegram.send_message(secrets.token, secrets.chat_id, text, secrets.topic_id, message_id)

        pin = partial(telegram.pin_message, secrets.token, secrets.chat_id)
        unpin = partial(telegram.unpin_message, secrets.token, secrets.chat_id)

        def send_admin(text: str) -> None:
            if secrets.admin_chat_id:
                telegram.send_message(secrets.token, secrets.admin_chat_id, text)
            else:
                send(text)

        state = load_state()
        save = save_state

    if command == "ping":
        send(texts["ping"]["text"])
        print("Готово")
        return 0

    extra = {"pin": pin, "unpin": unpin}
    # Лог GitHub відкритий для всіх, тому в перегляді там імен не показуємо.
    if not (offline and os.environ.get("GITHUB_ACTIONS")):
        people = parse_birthdays(read_setting("BIRTHDAYS"), log=print)
        extra["birthdays"] = partial(birthdays_on, people)
    if config.weather_enabled:
        extra["weather"] = partial(
            fetch_weather, config.latitude, config.longitude, config.timezone.key
        )
    agent = Agent(config, texts, state, send, send_admin, save, edit, reply, **extra)

    if command == "refresh":
        if agent.refresh():
            agent.save(agent.state)
            print("Повідомлення оновлено")
            return 0
        print("Немає сьогоднішнього повідомлення, яке можна змінити", file=sys.stderr)
        return 1

    if command in ("preview", "send-now"):
        snapshot = agent.fetch(config, agent.now())
        agent.send_full(snapshot, "on_demand")
        agent.save(agent.state)
        agent.pin_today()
        return 0
    if command == "check":
        result = agent.tick()
        print(f"Результат: {result}")
        return 1 if result == "no_data" else 0
    succeeded = agent.watch()
    if agent.handoff:
        request_handoff()
    return 0 if succeeded else 1


def request_handoff() -> None:
    """Просить GitHub Actions запустити наступного агента (крок у agent.yml)."""
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as file:
            file.write("handoff=true\n")


def main() -> int:
    # Консоль Windows і лог GitHub мають отримувати емодзі без помилок, одразу.
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

    parser = argparse.ArgumentParser(
        prog="python -m agent",
        description="Графік відключень світла в Telegram",
        formatter_class=argparse.RawTextHelpFormatter,
    )
    parser.add_argument(
        "command", choices=COMMANDS, help="\n".join(f"{k}: {v}" for k, v in COMMANDS.items())
    )
    parser.add_argument("--dry-run", action="store_true", help="друкувати замість надсилання")
    args = parser.parse_args()
    try:
        return run(args.command, args.dry_run)
    except (ConfigError, SourceError, telegram.TelegramError) as error:
        print(f"Помилка: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
