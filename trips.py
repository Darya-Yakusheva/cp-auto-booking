"""
Trip schedule for the standing CP commute.

This module reads the weekly schedule and expands it into concrete trips.
Each configured day is combined with the morning slot and the evening slot.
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


def _parse_departure(value):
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


def load_trips(path):
    """Expand the schedule file into one trip per day and slot.

    Each name in "days" is combined with the morning slot and the evening
    slot. check_interval_minutes stays in the file: it belongs to the whole
    schedule, not to one trip.

    Args:
        path: Path to the schedule JSON file.

    Returns:
        Monday morning, Monday evening, Thursday morning, and Thursday
        evening, in that order when the file lists those days.

    Raises:
        KeyError: If a required schedule key or day name is missing.
        ValueError: If a departure string is not HH:MM.
        json.JSONDecodeError: If the file is not valid JSON.
    """
    with open(path, encoding="utf-8") as schedule_file:
        schedule = json.load(schedule_file)

    stop_minutes_before = schedule["stop_minutes_before"]
    trips = []
    for day_name in schedule["days"]:
        for slot_name in ("morning", "evening"):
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


def next_departure(trip: Trip, now: datetime) -> datetime:
    """Return the soonest departure of this trip that is still ahead.

    Args:
        trip: Recurring weekday and clock time.
        now: Current moment. Converted to Europe/Lisbon.

    Returns:
        Departure datetime in Europe/Lisbon. A clock time that has already
        passed on its weekday moves to the next week.
    """
    now = now.astimezone(LISBON)
    days_ahead = (trip.weekday - now.weekday()) % 7
    departure = datetime.combine(
        now.date() + timedelta(days=days_ahead),
        trip.departure,
        tzinfo=LISBON,
    )
    if departure <= now:
        departure += timedelta(days=7)
    return departure


def opens_at(departure: datetime) -> datetime:
    """Return when booking for this departure starts.

    Args:
        departure: Train departure in Europe/Lisbon.

    Returns:
        Exactly 24 hours before departure. A Monday train starts on Sunday
        at the same clock time.
    """
    return departure - timedelta(hours=23, minutes=59, seconds=30)


def next_run(trip: Trip, now: datetime) -> tuple[datetime, datetime]:
    """Return when to start booking and when the train leaves.

    Args:
        trip: Recurring weekday and clock time.
        now: Current moment.

    Returns:
        Start time and departure, both in Europe/Lisbon. If the 24-hour
        window is already open, the start time is now.
    """
    departure = next_departure(trip, now)
    sale_start = opens_at(departure)
    now = now.astimezone(LISBON)
    if sale_start < now:
        sale_start = now
    return sale_start, departure


def travel_date(departure: datetime) -> str:
    """Return the website date for a departure.

    Args:
        departure: Train departure in Europe/Lisbon.

    Returns:
        The travel date as YYYY-MM-DD.
    """
    return departure.astimezone(LISBON).date().isoformat()


