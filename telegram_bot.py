"""
Send booking notices to Telegram and answer the schedule button.

The bot token and chat ids come from the environment. load_dotenv reads the
project .env file into that environment. os.getenv then reads one variable.
The same notice goes to the user chat and, when set, to the admin chat.
"""

import os
from datetime import datetime, timedelta

import telebot
from dotenv import load_dotenv
from telebot.types import Message, ReplyKeyboardMarkup

from trips import LISBON, regular_schedule

load_dotenv()

NOTICE_PAUSE = timedelta(hours=1)
"""timedelta: Shortest gap between repeated Telegram notices for one departure."""

REQUEST_TIMEOUT = 5
"""int: Seconds to wait for Telegram. Docker stops the process 10 seconds after SIGTERM."""

_warned = False
_bot: telebot.TeleBot | None = None

SCHEDULE_BUTTON = "Посмотреть расписание"
"""str: Reply-keyboard label that asks for the weekly timetable."""


def _client() -> telebot.TeleBot | None:
    """Return the shared Telegram client.

    Returns:
        The client for TELEGRAM_BOT_TOKEN. None when the token is unset.
    """
    global _bot
    token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    if not token:
        return None
    if _bot is None:
        _bot = telebot.TeleBot(token)
    return _bot


def notify(text: str) -> None:
    """Send one Telegram message to the user and to the admin.

    The user message also carries the reply keyboard, so the buttons stay
    under the message field. The admin receives the text only.

    Args:
        text: Message body. Secrets are not included.
    """
    global _warned
    user = os.getenv("TELEGRAM_CHAT_ID", "")
    admin = os.getenv("ADMIN_TELEGRAM_CHAT_ID", "")
    client = _client()
    if client is None or not user:
        if not _warned:
            print(
                "Telegram не настроен, сообщения только в терминале.\n"
                "Для настройки используйте файл .env "
                "и заполните переменные TELEGRAM_BOT_TOKEN и TELEGRAM_CHAT_ID."
            )
            _warned = True
        return
    chat_ids = {chat_id for chat_id in (user, admin) if chat_id}
    for chat_id in chat_ids:
        try:
            client.send_message(
                chat_id,
                text,
                reply_markup=menu_keyboard() if chat_id == user else None,
                timeout=REQUEST_TIMEOUT,
            )
        except Exception:
            print("Не удалось отправить сообщение в Telegram.")


def notify_hourly(
    sent: dict[tuple[datetime, str], datetime],
    departure: datetime,
    kind: str,
    text: str,
) -> None:
    """Send a repeated notice at most once per hour for one departure.

    Args:
        sent: Last time each departure and notice kind was sent.
        departure: Train departure this notice belongs to.
        kind: Notice kind, such as "no-seats" or "failed".
        text: Message body.
    """
    now = datetime.now(LISBON)
    key = (departure, kind)
    last = sent.get(key)
    if last is not None and now - last < NOTICE_PAUSE:
        return
    sent[key] = now
    notify(text)


def forget_notices(sent: dict[tuple[datetime, str], datetime], now: datetime) -> None:
    """Drop notices for departures that can no longer be selected.

    Args:
        sent: Last time each departure and notice kind was sent.
        now: Current moment in Europe/Lisbon.
    """
    for departure, kind in list(sent):
        if departure <= now:
            del sent[(departure, kind)]


def menu_keyboard() -> ReplyKeyboardMarkup:
    """Return the reply keyboard shown under the message field.

    Returns:
        One button. It stays under the field and does not cover half of
        the screen.
    """
    keyboard = ReplyKeyboardMarkup(resize_keyboard=True, is_persistent=True)
    keyboard.add(SCHEDULE_BUTTON)
    return keyboard


def listen_schedule(path: str) -> None:
    """Answer the schedule button until the process stops.

    Messages already waiting in Telegram are skipped. Only the user chat
    is read. Any other text is ignored.

    Args:
        path: Path to the schedule JSON file.
    """
    client = _client()
    user = os.getenv("TELEGRAM_CHAT_ID", "")
    if client is None or not user:
        return

    @client.message_handler(
        func=lambda message: str(message.chat.id) == user and message.text == SCHEDULE_BUTTON,
    )
    def show_schedule(_message: Message) -> None:
        try:
            notify(regular_schedule(path))
        except Exception:
            print("Не удалось отправить расписание.")

    client.infinity_polling(
        skip_pending=True,
        timeout=REQUEST_TIMEOUT,
        long_polling_timeout=REQUEST_TIMEOUT,
    )
