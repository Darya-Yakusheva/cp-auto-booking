"""
Trip schedule for the standing CP commute.

This module reads the weekly schedule and expands it into concrete trips.
Each configured day is combined with whichever of the morning and evening slots is present.
"""

import json
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

LISBON = ZoneInfo("Europe/Lisbon")
"""ZoneInfo: Timezone of the timetable and of every booking window."""

WEEKDAYS = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}
"""dict[str, int]: Schedule day names mapped to datetime.date.weekday numbers."""

STATIONS = {
    "Porto": "94-2006",
    "Lisbon": "94-31039",
}
"""dict[str, str]: Cities mapped to CP station ids."""

@dataclass(frozen=True)
class Trip:
    """One recurring train that the script may reserve.

    Attributes:
        weekday: Day of travel. Monday is 0 and Thursday is 3, matching
            datetime.date.weekday.
        origin: Departure station name, as written in the schedule.
        destination: Arrival station name, as written in the schedule.
        departure: Local departure time in the Lisbon timezone.
        stop_minutes_before: Minutes before departure when retries stop.
    """

    weekday: int
    origin: str
    destination: str
    departure: time
    stop_minutes_before: int


def _parse_departure(value: str) -> time:
    """Turn a schedule clock time into a datetime.time.

    Args:
        value: Hours and minutes separated by a colon, for example "06:45".

    Returns:
        The same clock time without a date.

    Raises:
        ValueError: If value does not contain two numeric parts.
    """
    hour, minute = value.split(":")
    return time(int(hour), int(minute))


def load_trips(path: str) -> list[Trip]:
    """Expand the schedule file into one trip per day and slot.

    Each name in "days" is combined with whichever of the morning and evening
    slots is present. A missing slot is skipped. check_interval_minutes stays
    in the file: it belongs to the whole schedule, not to one trip.

    Args:
        path: Path to the schedule JSON file.

    Returns:
        The configured day and slot pairs, morning before evening.

    Raises:
        KeyError: If a required schedule key, day name, or field inside a
            present slot is missing.
        ValueError: If a departure string is not HH:MM.
        json.JSONDecodeError: If the file is not valid JSON.
    """
    with open(path, encoding="utf-8") as schedule_file:
        schedule = json.load(schedule_file)

    stop_minutes_before = schedule["stop_minutes_before"]
    trips = []
    for day_name in schedule["days"]:
        for slot_name in ("morning", "evening"):
            if slot_name not in schedule:
                continue
            slot = schedule[slot_name]
            trips.append(
                Trip(
                    weekday=WEEKDAYS[day_name],
                    origin=slot["origin"],
                    destination=slot["destination"],
                    departure=_parse_departure(slot["departure"]),
                    stop_minutes_before=stop_minutes_before,
                )
            )
    return trips


def regular_schedule(path: str) -> str:
    """Return the weekly timetable as shown in Telegram.

    Args:
        path: Path to the schedule JSON file.

    Returns:
        One heading and one line for each direction. Days that share a
        direction are written together, such as Пн, чт.

    Raises:
        KeyError: If a required schedule key, day name, or field inside a
            present slot is missing.
        ValueError: If a departure string is not HH:MM.
        json.JSONDecodeError: If the file is not valid JSON.
    """
    weekday_names = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")
    lines = ["Постоянное расписание: "]
    groups: dict[tuple[str, str, time], list[int]] = {}
    for trip in load_trips(path):
        groups.setdefault((trip.origin, trip.destination, trip.departure), []).append(trip.weekday)
    for (origin, destination, departure_time), weekdays in groups.items():
        days = ", ".join(weekday_names[weekday] for weekday in weekdays)
        lines.append(f"{days[0].upper()}{days[1:]}. {origin} → {destination}, {departure_time:%H:%M}")
    return "\n".join(lines)


def retry_delay(path: str) -> timedelta:
    """Return how long a failed departure waits before another attempt.

    Args:
        path: Path to the schedule JSON file.

    Returns:
        The schedule pause between attempts for the same departure.

    Raises:
        KeyError: If check_interval_minutes is missing.
        json.JSONDecodeError: If the file is not valid JSON.
    """
    with open(path, encoding="utf-8") as schedule_file:
        minutes = json.load(schedule_file)["check_interval_minutes"]
    return timedelta(minutes=minutes)


def next_departure(trip: Trip, now: datetime) -> datetime:
    """Return the soonest departure of this trip that is still ahead.

    Args:
        trip: Recurring weekday and clock time.
        now: Current moment. Converted to Europe/Lisbon.

    Returns:
        Departure datetime in Europe/Lisbon. A clock time that has already
        passed on its weekday moves to the next week and keeps the same
        clock time when the clocks change.
    """
    now = now.astimezone(LISBON)
    days_ahead = (trip.weekday - now.weekday()) % 7
    departure = datetime.combine(
        now.date() + timedelta(days=days_ahead),
        trip.departure,
        tzinfo=LISBON,
    )
    if departure <= now:
        departure = datetime.combine(
            departure.date() + timedelta(days=7),
            trip.departure,
            tzinfo=LISBON,
        )
    return departure


def opens_at(departure: datetime) -> datetime:
    """Return when booking for this departure starts.

    Args:
        departure: Train departure in Europe/Lisbon.

    Returns:
        24 hours before departure. A Monday train starts on Sunday
        at the same clock time.
    """
    return departure - timedelta(hours=23, minutes=59, seconds=30)


def travel_date(departure: datetime) -> str:
    """Return the website date for a departure.

    Args:
        departure: Train departure in Europe/Lisbon.

    Returns:
        The travel date as YYYY-MM-DD.
    """
    return departure.astimezone(LISBON).date().isoformat()


