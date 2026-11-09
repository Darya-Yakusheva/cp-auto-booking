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
from telebot.types import CallbackQuery, InlineKeyboardMarkup, Message

from closed import load_closed, remember, wake_closed_wait
from telegram_keyboards import (
    SCHEDULE_BUTTON,
    SKIP_BACK_DATA,
    SKIP_BUTTON,
    confirm_keyboard,
    menu_keyboard,
    skip_keyboard,
)
from trips import LISBON, occurrence_text, schedule_notice, skippable

load_dotenv()

NOTICE_PAUSE = timedelta(hours=1)
"""timedelta: Shortest gap between repeated Telegram notices for one departure."""

REQUEST_TIMEOUT = 5
"""int: Seconds to wait for Telegram. Docker stops the process 10 seconds after SIGTERM."""

_warned = False
_bot: telebot.TeleBot | None = None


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


def report(text: str) -> None:
    """Print a notice and send the same text to Telegram.

    Args:
        text: Notice body.
    """
    print(f"{text}\n")
    notify(text)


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


def show_skips(path: str, chat_id: int | str) -> None:
    """Send the skip list to one chat.

    Args:
        path: Path to the schedule JSON file.
        chat_id: User chat that asked for the list.
    """
    client = _client()
    if client is None:
        return
    try:
        closed = load_closed(os.getenv("CLOSED_PATH", "closed.json"))
        client.send_message(
            chat_id,
            "Какой рейс пропустить?",
            reply_markup=skip_keyboard(path, closed, datetime.now(LISBON)),
            timeout=REQUEST_TIMEOUT,
        )
    except (Exception, SystemExit):
        report("Не удалось показать рейсы для пропуска.")


def hide_skips(call: CallbackQuery) -> None:
    """Remove the skip buttons from the message that showed them.

    The reply keyboard under the message field stays.

    Args:
        call: The Назад press from the user chat.
    """
    client = _client()
    message = call.message
    if client is None or message is None:
        return
    try:
        client.answer_callback_query(call.id)
        client.edit_message_reply_markup(
            message.chat.id,
            message.message_id,
            reply_markup=InlineKeyboardMarkup(),
            timeout=REQUEST_TIMEOUT,
        )
    except Exception:
        report("Не удалось закрыть список пропуска.")


def ask_skip(path: str, call: CallbackQuery) -> None:
    """Ask whether to skip the departure chosen from the list.

    Args:
        path: Path to the schedule JSON file.
        call: The press on one departure button.
    """
    client = _client()
    message = call.message
    if client is None or message is None:
        return
    try:
        client.answer_callback_query(call.id)
        departure = datetime.fromisoformat(call.data.removeprefix("skip:"))
        closed = load_closed(os.getenv("CLOSED_PATH", "closed.json"))
        rows = skippable(path, closed, datetime.now(LISBON))
        trip = next((item for moment, item in rows if moment == departure), None)
        if trip is None:
            report("Этот рейс уже нельзя пропустить.")
            return
        client.edit_message_text(
            f"Пропустить {occurrence_text(trip, departure)}?",
            message.chat.id,
            message.message_id,
            reply_markup=confirm_keyboard(departure),
            timeout=REQUEST_TIMEOUT,
        )
    except (Exception, SystemExit):
        report("Не удалось запросить подтверждение пропуска.")


def save_skip(path: str, call: CallbackQuery) -> None:
    """Remember the chosen departure and tell the user it was skipped.

    Args:
        path: Path to the schedule JSON file.
        call: The Да press from the user chat.
    """
    client = _client()
    message = call.message
    if client is None or message is None:
        return
    try:
        client.answer_callback_query(call.id)
        departure = datetime.fromisoformat(call.data.removeprefix("skip-yes:")).astimezone(LISBON)
        closed_path = os.getenv("CLOSED_PATH", "closed.json")
        closed = load_closed(closed_path)
        rows = skippable(path, closed, datetime.now(LISBON))
        trip = next((item for moment, item in rows if moment == departure), None)
        if trip is None:
            report("Этот рейс уже нельзя пропустить.")
            return
        remember(closed, departure, "skipped", closed_path)
        wake_closed_wait()
        text = f"Пропущено: {occurrence_text(trip, departure)}."
        client.edit_message_text(
            text,
            message.chat.id,
            message.message_id,
            reply_markup=InlineKeyboardMarkup(),
            timeout=REQUEST_TIMEOUT,
        )
        report(text)
    except (Exception, SystemExit):
        report("Не удалось пропустить рейс.")


def listen_schedule(path: str) -> None:
    """Answer the menu buttons until the process stops.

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
            closed = load_closed(os.getenv("CLOSED_PATH", "closed.json"))
            notify(schedule_notice(path, closed, datetime.now(LISBON)))
        except Exception:
            print("Не удалось отправить расписание.")

    @client.message_handler(
        func=lambda message: str(message.chat.id) == user and message.text == SKIP_BUTTON,
    )
    def show_skip_list(message: Message) -> None:
        show_skips(path, message.chat.id)

    @client.callback_query_handler(
        func=lambda call: (
            call.message is not None
            and str(call.message.chat.id) == user
            and call.data == SKIP_BACK_DATA
        ),
    )
    def close_skip_list(call: CallbackQuery) -> None:
        hide_skips(call)

    @client.callback_query_handler(
        func=lambda call: (
            call.message is not None
            and str(call.message.chat.id) == user
            and call.data.startswith("skip:")
            and not call.data.startswith("skip-yes:")
            and call.data != SKIP_BACK_DATA
        ),
    )
    def choose_skip(call: CallbackQuery) -> None:
        ask_skip(path, call)

    @client.callback_query_handler(
        func=lambda call: (
            call.message is not None
            and str(call.message.chat.id) == user
            and call.data.startswith("skip-yes:")
        ),
    )
    def confirm_skip(call: CallbackQuery) -> None:
        save_skip(path, call)

    client.infinity_polling(
        skip_pending=True,
        timeout=REQUEST_TIMEOUT,
        long_polling_timeout=REQUEST_TIMEOUT,
    )
