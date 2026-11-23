"""
Telegram keyboards for the booking menu.

Reply buttons stay under the message field. Inline buttons appear under one
message and are used to pick a trip.
"""

from datetime import datetime

from telebot.types import InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardMarkup

from trips import cancellable, occurrence_text

SCHEDULE_BUTTON = "Посмотреть расписание"
"""str: Reply-keyboard label that asks for the weekly timetable."""

SKIP_BUTTON = "Пропустить поездку"
"""str: Reply-keyboard label that opens the list of trips to skip."""

ONCE_BUTTON = "Добавить разовую поездку"
"""str: Reply-keyboard label that starts a trip outside the weekly schedule."""

SKIP_BACK = "Назад"
"""str: Inline button that closes the skip list and leaves the main menu."""

SKIP_BACK_DATA = "skip:back"
"""str: Callback data for the button that closes the skip list."""


def menu_keyboard() -> ReplyKeyboardMarkup:
    """Return the reply keyboard shown under the message field.

    Returns:
        The schedule button, the skip button, and the one-off trip button,
        each on its own row. They stay under the field and do not cover
        half of the screen.
    """
    keyboard = ReplyKeyboardMarkup(resize_keyboard=True, is_persistent=True, row_width=1)
    keyboard.add(SCHEDULE_BUTTON, SKIP_BUTTON, ONCE_BUTTON)
    return keyboard


def skip_keyboard(
    path: str,
    closed: dict[datetime, str],
    now: datetime,
) -> InlineKeyboardMarkup:
    """Return one inline button for each trip that can still be skipped.

    Args:
        path: Path to the schedule JSON file.
        closed: Departures that must not be booked again, with the reason.
        now: Current moment.

    Returns:
        One button per row. Its text is the departure line. Its callback
        data starts with skip: and contains the departure in ISO format.
        The last button closes this list.
    """
    keyboard = InlineKeyboardMarkup(row_width=1)
    for departure, trip in cancellable(path, closed, now):
        keyboard.add(
            InlineKeyboardButton(
                occurrence_text(trip, departure),
                callback_data=f"skip:{departure.isoformat()}",
            )
        )
    keyboard.add(InlineKeyboardButton(SKIP_BACK, callback_data=SKIP_BACK_DATA))
    return keyboard


def confirm_keyboard(departure: datetime) -> InlineKeyboardMarkup:
    """Return Да and Нет for one departure.

    Args:
        departure: The occurrence the user picked. Its ISO form is stored
            on Да.

    Returns:
        Two buttons. Нет closes the list, the same way as Назад.
    """
    keyboard = InlineKeyboardMarkup(row_width=2)
    keyboard.add(
        InlineKeyboardButton("Да", callback_data=f"skip-yes:{departure.isoformat()}"),
        InlineKeyboardButton("Нет", callback_data=SKIP_BACK_DATA),
    )
    return keyboard
