"""Мінімальний клієнт Telegram Bot API."""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass

LIMIT = 4096
CAPTION_LIMIT = 1024


class TelegramError(Exception):
    pass


@dataclass(frozen=True)
class Photo:
    """Графік картинкою з підписом."""

    caption: str
    image: bytes


class ScheduleText(str):
    """Текст із графіком: на відміну від службових повідомлень, іде з кнопками."""


def fits_caption(text: str) -> bool:
    """Telegram рахує довжину підпису без HTML-тегів."""
    return len(re.sub(r"<[^>]+>", "", text)) <= CAPTION_LIMIT


def keyboard(buttons: list[dict] | None) -> dict | None:
    """Кнопки-посилання в один ряд."""
    if not buttons:
        return None
    return {"inline_keyboard": [[{"text": b["text"], "url": b["url"]} for b in buttons]]}


def multipart(fields: dict, image: bytes) -> tuple[bytes, str]:
    """Тіло запиту з файлом "photo"; повертає (тіло, Content-Type)."""
    boundary = uuid.uuid4().hex
    parts = []
    for name, value in fields.items():
        if not isinstance(value, str):
            value = json.dumps(value, ensure_ascii=False)
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
        )
    parts.append(
        f'--{boundary}\r\nContent-Disposition: form-data; name="photo"; filename="schedule.png"\r\n'
        "Content-Type: image/png\r\n\r\n".encode()
    )
    parts += [image, f"\r\n--{boundary}--\r\n".encode()]
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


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


def call(token: str, method: str, payload: dict, image: bytes | None = None, retry: bool = True) -> object:
    if image is None:
        data, content_type = json.dumps(payload).encode(), "application/json"
    else:
        data, content_type = multipart(payload, image)
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/{method}",
        data=data,
        headers={"Content-Type": content_type},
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
        return call(token, method, payload, image, retry=False)
    raise TelegramError(f"{method}: {body.get('description', 'невідома помилка')}")


def _text_payload(chat_id: str, text: str) -> dict:
    return {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "link_preview_options": {"is_disabled": True},
    }


def send_message(
    token: str,
    chat_id: str,
    text: str,
    topic_id: int | None = None,
    reply_to: int | None = None,
    markup: dict | None = None,
) -> list[int]:
    """Повертає ID надісланих повідомлень (їх кілька, якщо текст довелося поділити)."""
    ids = []
    chunks = split_message(text)
    for index, chunk in enumerate(chunks):
        payload = _text_payload(chat_id, chunk)
        if topic_id is not None:
            payload["message_thread_id"] = topic_id
        if reply_to is not None:
            payload["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
        if markup and index == len(chunks) - 1:
            payload["reply_markup"] = markup
        ids.append(call(token, "sendMessage", payload)["message_id"])
    return ids


def send_photo(
    token: str, chat_id: str, photo: Photo, topic_id: int | None = None, markup: dict | None = None
) -> list[int]:
    payload = {"chat_id": chat_id, "caption": photo.caption, "parse_mode": "HTML"}
    if topic_id is not None:
        payload["message_thread_id"] = topic_id
    if markup:
        payload["reply_markup"] = markup
    return [call(token, "sendPhoto", payload, photo.image)["message_id"]]


def _try_edit(token: str, method: str, payload: dict, image: bytes | None = None) -> bool:
    try:
        files = () if image is None else (image,)
        call(token, method, payload, *files)
    except TelegramError as error:
        reason = str(error).lower()
        if "message is not modified" in reason:
            return True
        # Повідомлення видалили, Telegram більше не дає його змінити
        # або воно іншого виду (текст замість фото чи навпаки).
        gone = (
            "message to edit not found",
            "message can't be edited",
            "there is no text in the message",
            "there is no media in the message",
        )
        if any(phrase in reason for phrase in gone):
            return False
        raise
    return True


def edit_message(
    token: str, chat_id: str, message_ids: list[int], content: str | Photo, markup: dict | None = None
) -> bool:
    """Замінює раніше надіслане. False — редагувати нічого, треба надіслати нове.

    Тимчасові помилки (мережа тощо) піднімаються як TelegramError.
    """
    extra = {"reply_markup": markup} if markup else {}
    if isinstance(content, Photo):
        if len(message_ids) != 1:
            return False
        media = {"type": "photo", "media": "attach://photo", "caption": content.caption, "parse_mode": "HTML"}
        payload = {"chat_id": chat_id, "message_id": message_ids[0], "media": media, **extra}
        return _try_edit(token, "editMessageMedia", payload, content.image)

    chunks = split_message(content)
    if len(chunks) != len(message_ids):
        return False
    for index, (message_id, chunk) in enumerate(zip(message_ids, chunks)):
        payload = _text_payload(chat_id, chunk) | {"message_id": message_id}
        if index == len(chunks) - 1:
            payload |= extra
        if not _try_edit(token, "editMessageText", payload):
            return False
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
