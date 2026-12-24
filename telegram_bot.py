"""
Send booking notices to Telegram and answer the schedule button.

The bot token and chat ids come from the environment. load_dotenv reads the
project .env file into that environment. os.getenv then reads one variable.
The same notice goes to the user chat and, when set, to the admin chat.
"""

import json
import os
import threading
from datetime import date, datetime, time, timedelta

import telebot
from dotenv import load_dotenv
from telebot.types import CallbackQuery, InlineKeyboardMarkup, Message

from closed import load_closed, remember, wake_closed_wait
from telegram_keyboards import (
    ONCE_BUTTON,
    SCHEDULE_BUTTON,
    SKIP_BACK_DATA,
    SKIP_BUTTON,
    confirm_keyboard,
    menu_keyboard,
    skip_keyboard,
)
from trips import LISBON, STATIONS, cancellable, moment_text, occurrence_text, schedule_notice

load_dotenv()

NOTICE_PAUSE = timedelta(hours=1)
"""timedelta: Shortest gap between repeated Telegram notices for one departure."""

REQUEST_TIMEOUT = 5
"""int: Seconds to wait for Telegram. Docker stops the process 10 seconds after SIGTERM."""

_warned = False
_bot: telebot.TeleBot | None = None
_once_waiting: set[str] = set()
_once_lock = threading.Lock()
"""Lock: One read-and-write of the one-off trip file at a time."""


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


def parse_once(text: str) -> tuple[date, str, str, time] | None:
    """Read one one-off trip from a chat line.

    Args:
        text: Date, origin, destination, and clock time. Station names
            may contain spaces and must match STATIONS exactly.

    Returns:
        The travel date, origin, destination, and clock time. None when
        the line has a different shape, an unknown station, or the same
        station at both ends.
    """
    parts = text.split()
    if len(parts) < 4:
        return None
    raw_date = parts[0]
    raw_clock = parts[-1]
    middle = " ".join(parts[1:-1])
    origin = ""
    destination = ""
    for name in sorted(STATIONS, key=len, reverse=True):
        prefix = f"{name} "
        if not middle.startswith(prefix):
            continue
        rest = middle[len(prefix):]
        if rest in STATIONS:
            origin = name
            destination = rest
            break
    if not origin or origin == destination:
        return None
    try:
        travel = date.fromisoformat(raw_date)
        clock = time.fromisoformat(raw_clock)
    except ValueError:
        return None
    return travel, origin, destination, clock


def save_once(travel: date, origin: str, destination: str, clock: time) -> None:
    """Store one trip that is not in the weekly schedule.

    A trip with the same departure moment replaces the earlier one.
    A scheduler waiting for a later trip wakes after the write.

    Args:
        travel: Travel date.
        origin: Departure station name, such as Porto Campanhã.
        destination: Arrival station name, such as Lisboa Santa Apolónia.
        clock: Departure time.

    Raises:
        SystemExit: The one-off file cannot be read or written.
    """
    path = os.getenv("ONCE_PATH", "once.json")
    departure = datetime(
        travel.year,
        travel.month,
        travel.day,
        clock.hour,
        clock.minute,
        tzinfo=LISBON,
    )
    with _once_lock:
        saved: dict[str, dict[str, str]] = {}
        if os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as once_file:
                    loaded = json.load(once_file)
            except (OSError, json.JSONDecodeError) as error:
                raise SystemExit(f"Не удалось прочитать {path}: {error}") from error
            if not isinstance(loaded, dict):
                raise SystemExit(f"Файл {path} должен содержать объект с поездками.")
            saved = loaded
        saved[departure.isoformat()] = {"origin": origin, "destination": destination}
        temporary = f"{path}.tmp"
        try:
            with open(temporary, "w", encoding="utf-8") as once_file:
                json.dump(saved, once_file, ensure_ascii=False, indent=2, sort_keys=True)
                once_file.write("\n")
                once_file.flush()
                os.fsync(once_file.fileno())
            os.replace(temporary, path)
        except OSError as error:
            raise SystemExit(f"Не удалось записать {path}: {error}") from error
    wake_closed_wait()


def load_once(path: str) -> list[tuple[datetime, str, str]]:
    """Return one-off trips saved from Telegram.

    Args:
        path: Path to the one-off JSON file. A missing file is an empty list.

    Returns:
        Departure in Europe/Lisbon, origin, and destination, earliest first.

    Raises:
        SystemExit: The file exists but is not a map of departures to stations.
    """
    if not os.path.exists(path):
        return []
    with _once_lock:
        try:
            with open(path, encoding="utf-8") as once_file:
                loaded = json.load(once_file)
        except (OSError, json.JSONDecodeError) as error:
            raise SystemExit(f"Не удалось прочитать {path}: {error}") from error
    if not isinstance(loaded, dict):
        raise SystemExit(f"Файл {path} должен содержать объект с поездками.")
    rows: list[tuple[datetime, str, str]] = []
    for raw_departure, trip in loaded.items():
        if not isinstance(trip, dict):
            raise SystemExit(f"Файл {path} содержит неверную поездку {raw_departure}.")
        origin = trip.get("origin")
        destination = trip.get("destination")
        if origin not in STATIONS or destination not in STATIONS or origin == destination:
            raise SystemExit(f"Файл {path} содержит неверные станции для {raw_departure}.")
        try:
            departure = datetime.fromisoformat(raw_departure).astimezone(LISBON)
        except (TypeError, ValueError):
            raise SystemExit(f"Файл {path} содержит неверную дату {raw_departure}.") from None
        rows.append((departure, origin, destination))
    rows.sort(key=lambda item: item[0])
    return rows


def ask_once(chat_id: int | str) -> None:
    """Ask for one trip that is not in the weekly schedule.

    The next text from this chat is read as the trip line.

    Args:
        chat_id: User chat that pressed the one-off button.
    """
    client = _client()
    if client is None:
        return
    try:
        client.send_message(
            chat_id,
            "Напишите дату, откуда, куда и время как в примере:\n"
            "2026-12-28 Porto Campanhã Lisboa Santa Apolónia 06:36",
            timeout=REQUEST_TIMEOUT,
        )
    except (Exception, SystemExit):
        report("Не удалось запросить разовую поездку.")
        return
    _once_waiting.add(str(chat_id))


def read_once(message: Message) -> None:
    """Reply to the trip line that follows the one-off prompt.

    A line that does not parse leaves the chat waiting for another try.

    Args:
        message: The next text from the user chat.
    """
    client = _client()
    if client is None or message.text is None:
        return
    parsed = parse_once(message.text)
    if parsed is None:
        reply = (
            "Не разобрал. Напишите как в примере:\n"
            "2026-12-28 Porto Campanhã Lisboa Santa Apolónia 06:36"
        )
    else:
        travel, origin, destination, clock = parsed
        try:
            save_once(travel, origin, destination, clock)
        except SystemExit:
            reply = "Не удалось записать разовую поездку."
        else:
            _once_waiting.discard(str(message.chat.id))
            departure = datetime.combine(travel, clock, tzinfo=LISBON)
            reply = (
                f"Разовая поездка: {origin} → {destination}, "
                f"{moment_text(departure)}."
            )
    try:
        client.send_message(message.chat.id, reply, timeout=REQUEST_TIMEOUT)
    except (Exception, SystemExit):
        report("Не удалось ответить на разовую поездку.")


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
        rows = cancellable(path, closed, datetime.now(LISBON))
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
        rows = cancellable(path, closed, datetime.now(LISBON))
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

    @client.message_handler(
        func=lambda message: str(message.chat.id) == user and message.text == ONCE_BUTTON,
    )
    def show_once(message: Message) -> None:
        ask_once(message.chat.id)

    @client.message_handler(
        func=lambda message: (
            str(message.chat.id) == user
            and str(message.chat.id) in _once_waiting
            and message.text not in (SCHEDULE_BUTTON, SKIP_BUTTON, ONCE_BUTTON)
        ),
    )
    def take_once(message: Message) -> None:
        read_once(message)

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
