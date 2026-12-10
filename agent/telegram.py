"""Мінімальний клієнт Telegram Bot API."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

LIMIT = 4096


class TelegramError(Exception):
    pass


def split_message(text: str, limit: int = LIMIT) -> list[str]:
    """Ділить довгий текст по порожніх рядках, а за потреби — по рядках."""
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    current = ""
    for block in text.split("\n\n"):
        pieces = [block] if len(block) <= limit else block.split("\n")
        for index, piece in enumerate(pieces):
            joiner = "\n\n" if index == 0 else "\n"
            candidate = f"{current}{joiner}{piece}" if current else piece
            if len(candidate) <= limit:
                current = candidate
            else:
                if current:
                    chunks.append(current)
                current = piece[:limit]
    if current:
        chunks.append(current)
    return chunks


def call(token: str, method: str, payload: dict, retry: bool = True) -> object:
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/{method}",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    # Повідомлення про помилки не повинні містити адресу: в ній є токен.
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            body = json.load(response)
    except urllib.error.HTTPError as error:
        try:
            body = json.load(error)
        except ValueError:
            raise TelegramError(f"{method}: HTTP {error.code}") from None
    except (urllib.error.URLError, OSError, ValueError) as error:
        raise TelegramError(f"{method}: мережа ({type(error).__name__})") from None

    if body.get("ok"):
        return body["result"]
    wait = (body.get("parameters") or {}).get("retry_after")
    if retry and wait and wait <= 60:
        time.sleep(wait)
        return call(token, method, payload, retry=False)
    raise TelegramError(f"{method}: {body.get('description', 'невідома помилка')}")


def _text_payload(chat_id: str, text: str) -> dict:
    return {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "link_preview_options": {"is_disabled": True},
    }


def send_message(
    token: str, chat_id: str, text: str, topic_id: int | None = None, reply_to: int | None = None
) -> list[int]:
    """Повертає ID надісланих повідомлень (їх кілька, якщо текст довелося поділити)."""
    ids = []
    for chunk in split_message(text):
        payload = _text_payload(chat_id, chunk)
        if topic_id is not None:
            payload["message_thread_id"] = topic_id
        if reply_to is not None:
            payload["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
        ids.append(call(token, "sendMessage", payload)["message_id"])
    return ids


def edit_message(token: str, chat_id: str, message_ids: list[int], text: str) -> bool:
    """Замінює текст раніше надісланого. False — редагувати нічого, треба надіслати нове.

    Тимчасові помилки (мережа тощо) піднімаються як TelegramError.
    """
    chunks = split_message(text)
    if len(chunks) != len(message_ids):
        return False
    for message_id, chunk in zip(message_ids, chunks):
        try:
            call(token, "editMessageText", _text_payload(chat_id, chunk) | {"message_id": message_id})
        except TelegramError as error:
            reason = str(error).lower()
            if "message is not modified" in reason:
                continue
            # Повідомлення видалили або Telegram більше не дає його змінити.
            if "message to edit not found" in reason or "message can't be edited" in reason:
                return False
            raise
    return True


def pin_message(token: str, chat_id: str, message_id: int) -> None:
    """Закріплює без сповіщення учасників. Боту потрібне право закріплювати."""
    try:
        call(
            token,
            "pinChatMessage",
            {"chat_id": chat_id, "message_id": message_id, "disable_notification": True},
        )
    except TelegramError as error:
        if "not_modified" not in str(error).lower():  # уже закріплене
            raise


def unpin_message(token: str, chat_id: str, message_id: int) -> None:
    call(token, "unpinChatMessage", {"chat_id": chat_id, "message_id": message_id})


def list_chats(token: str) -> list[tuple[int, str, int | None]]:
    """Чати, які бот бачив нещодавно: (id, назва, id теми)."""
    seen = {}
    for update in call(token, "getUpdates", {}):
        event = update.get("message") or update.get("channel_post") or update.get("my_chat_member")
        if not event:
            continue
        chat = event["chat"]
        topic = event.get("message_thread_id") if event.get("is_topic_message") else None
        title = chat.get("title") or chat.get("first_name", "")
        seen[(chat["id"], topic)] = (chat["id"], title, topic)
    return list(seen.values())
