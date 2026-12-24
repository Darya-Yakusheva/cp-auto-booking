"""
Trip schedule for the standing CP commute.

This module reads the weekly schedule and expands it into concrete trips.
Each configured day is combined with whichever of the morning and evening slots is present.
"""

import json
import os
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

LISBON = ZoneInfo("Europe/Lisbon")
"""ZoneInfo: Timezone of the timetable and of every booking window."""

WEEKDAYS = (
    ("monday", "пн"),
    ("tuesday", "вт"),
    ("wednesday", "ср"),
    ("thursday", "чт"),
    ("friday", "пт"),
    ("saturday", "сб"),
    ("sunday", "вс"),
)
"""tuple[tuple[str, str], ...]: Weekday order. Each item is the schedule name and the short Russian name. Monday is first."""

STATIONS = {
    "Porto Campanhã": "94-2006",
    "Lisboa Oriente": "94-31039",
    "Lisboa Santa Apolónia": "94-30007",
    "Coimbra-B": "94-36004"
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
        try:
            weekday = next(index for index, (name, _) in enumerate(WEEKDAYS) if name == day_name)
        except StopIteration:
            raise KeyError(day_name) from None
        for slot_name in ("morning", "evening"):
            if slot_name not in schedule:
                continue
            slot = schedule[slot_name]
            trips.append(
                Trip(
                    weekday=weekday,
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
    lines = ["Постоянное расписание: "]
    groups: dict[tuple[str, str, time], list[int]] = {}
    for trip in load_trips(path):
        groups.setdefault((trip.origin, trip.destination, trip.departure), []).append(trip.weekday)
    for (origin, destination, departure_time), weekdays in groups.items():
        days = ", ".join(WEEKDAYS[weekday][1] for weekday in weekdays)
        lines.append(
            f"{days[0].upper()}{days[1:]}. {origin} → {destination}, в {departure_time:%H:%M}"
        )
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


def next_open(trip: Trip, closed: dict[datetime, str], now: datetime) -> datetime:
    """Return the soonest departure of this trip that can still be booked.

    Args:
        trip: Recurring weekday and clock time.
        closed: Departures that must not be booked again, with the reason.
        now: Current moment. Converted to Europe/Lisbon.

    Returns:
        Departure in Europe/Lisbon. A closed departure, or one inside the
        stop window, moves to the same slot next week.
    """
    now = now.astimezone(LISBON)
    departure = next_departure(trip, now)
    while departure in closed or departure - now <= timedelta(minutes=trip.stop_minutes_before):
        departure = next_departure(trip, departure)
    return departure


def skippable(
    path: str,
    closed: dict[datetime, str],
    now: datetime,
) -> list[tuple[datetime, Trip]]:
    """Return the next open occurrence of each weekly trip.

    Args:
        path: Path to the schedule JSON file.
        closed: Departures that must not be booked again, with the reason.
        now: Current moment. Converted to Europe/Lisbon.

    Returns:
        Departure and trip pairs, earliest departure first. A closed
        departure, or one inside the stop window, is replaced by the
        same slot next week.
    """
    rows: list[tuple[datetime, Trip]] = []
    for trip in load_trips(path):
        rows.append((next_open(trip, closed, now), trip))
    rows.sort(key=lambda item: item[0])
    return rows


def cancellable(
    path: str,
    closed: dict[datetime, str],
    now: datetime,
) -> list[tuple[datetime, Trip]]:
    """Return weekly and one-off trips that can still be skipped.

    Args:
        path: Path to the schedule JSON file.
        closed: Departures that must not be booked again, with the reason.
        now: Current moment. Converted to Europe/Lisbon.

    Returns:
        Departure and trip pairs, earliest first. A past, closed, or
        stopped one-off trip is left out. A one-off that matches a weekly
        departure is left out too.
    """
    from telegram_bot import load_once

    now = now.astimezone(LISBON)
    rows = skippable(path, closed, now)
    seen = {(departure, trip.origin, trip.destination) for departure, trip in rows}
    weekly = load_trips(path)
    stop = weekly[0].stop_minutes_before if weekly else 0
    for departure, origin, destination in load_once(os.getenv("ONCE_PATH", "once.json")):
        if departure <= now or departure in closed:
            continue
        if departure - now <= timedelta(minutes=stop):
            continue
        if (departure, origin, destination) in seen:
            continue
        rows.append((
            departure,
            Trip(
                weekday=departure.weekday(),
                origin=origin,
                destination=destination,
                departure=departure.time().replace(microsecond=0),
                stop_minutes_before=stop,
            ),
        ))
    rows.sort(key=lambda item: item[0])
    return rows


def moment_text(moment: datetime) -> str:
    """Return one moment as shown in notices.

    Args:
        moment: Instant to show. Converted to Europe/Lisbon.

    Returns:
        Weekday, date, and clock time, such as чт, 2026-12-17 в 06:36.
    """
    moment = moment.astimezone(LISBON)
    weekday = WEEKDAYS[moment.weekday()][1]
    return f"{weekday}, {moment:%Y-%m-%d} в {moment:%H:%M}"


def occurrence_text(trip: Trip, departure: datetime) -> str:
    """Return one departure as shown on a Telegram button.

    Args:
        trip: Origin and destination.
        departure: This occurrence. Converted to Europe/Lisbon.

    Returns:
        A line such as Porto Campanhã → Lisboa Santa Apolónia, чт, 2026-12-17 в 06:36.
    """
    return f"{trip.origin} → {trip.destination}, {moment_text(departure)}"


_CLOSED_REASON = {
    "skipped": "пропущен",
    "purchased": "куплен",
    "missing": "нет поезда",
    "unconfirmed": "не подтверждён",
}
"""dict[str, str]: Closed-file reason mapped to the word shown in the schedule."""


def _trip_at(trips: list[Trip], departure: datetime) -> Trip | None:
    """Return the weekly trip that occupies this clock time.

    Args:
        trips: Trips loaded from the schedule.
        departure: One occurrence in Europe/Lisbon.

    Returns:
        The trip with the same weekday and clock time, or None when the
        schedule no longer has that slot.
    """
    clock = departure.time().replace(microsecond=0)
    for trip in trips:
        if trip.weekday == departure.weekday() and trip.departure == clock:
            return trip
    return None


def schedule_notice(path: str, closed: dict[datetime, str], now: datetime) -> str:
    """Return the timetable, the next open trips, and the closed ones.

    Args:
        path: Path to the schedule JSON file.
        closed: Departures that must not be booked again, with the reason.
        now: Current moment. Converted to Europe/Lisbon.

    Returns:
        The standing weekly timetable, then one line for each next trip
        that can still be booked, weekly and one-off together, earliest
        first. A past, closed, or stopped one-off trip is left out.
        Closed departures that have not left yet follow in their own
        section. A closed one-off trip keeps the route saved for it.
        A file with no closed departures omits that section.
    """
    from telegram_bot import load_once

    now = now.astimezone(LISBON)
    open_trips = skippable(path, closed, now)
    rows: list[tuple[datetime, str]] = [
        (departure, occurrence_text(trip, departure))
        for departure, trip in open_trips
    ]
    weekly = {(departure, trip.origin, trip.destination) for departure, trip in open_trips}
    trips = load_trips(path)
    stop = trips[0].stop_minutes_before if trips else 0
    for departure, origin, destination in load_once(os.getenv("ONCE_PATH", "once.json")):
        if departure <= now or departure in closed:
            continue
        if departure - now <= timedelta(minutes=stop):
            continue
        if (departure, origin, destination) in weekly:
            continue
        shown = f"{origin} → {destination}, {moment_text(departure)}"
        rows.append((departure, shown))
    rows.sort(key=lambda item: item[0])
    lines = [regular_schedule(path), "", "Ближайшие рейсы:"]
    for _departure, shown in rows:
        lines.append(shown)
    once = {
        departure: (origin, destination)
        for departure, origin, destination in load_once(os.getenv("ONCE_PATH", "once.json"))
    }
    closed_lines = []
    for departure, reason in sorted(closed.items()):
        moment = departure.astimezone(LISBON)
        if moment <= now:
            continue
        stations = once.get(moment)
        if stations is not None:
            origin, destination = stations
            shown = f"{origin} → {destination}, {moment_text(moment)}"
        else:
            trip = _trip_at(trips, moment)
            shown = occurrence_text(trip, moment) if trip is not None else moment_text(moment)
        closed_lines.append(f"{shown}, {_CLOSED_REASON.get(reason, reason)}")
    if closed_lines:
        lines.extend(["", "Закрытые:", *closed_lines])
    return "\n".join(lines)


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


