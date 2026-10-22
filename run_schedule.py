"""
Wait for each scheduled CP trip and book it when its sale opens.

The travel date is the next matching weekday. A completed purchase is
kept in memory until that train has left, so the same departure is not
booked again.
"""

import json
import time
import traceback
from datetime import datetime, timedelta

from book_once import book
from telegram_bot import forget_notices, notify, notify_hourly
from trips import LISBON, STATIONS, Trip, load_trips, next_departure, opens_at, travel_date


def wait_until(moment: datetime) -> None:
    """Sleep until a moment in Europe/Lisbon.

    Args:
        moment: When the next booking may start.
    """
    while True:
        remaining = (moment - datetime.now(LISBON)).total_seconds()
        if remaining <= 0:
            return
        time.sleep(min(remaining, 60))


def _upcoming(
    path: str,
    now: datetime,
    booked: set[datetime],
    retry_after: dict[datetime, datetime],
) -> list[tuple[datetime, datetime, Trip]]:
    """Return the next attempt, departure, and trip for each unbooked train.

    Args:
        path: Path to the schedule JSON file.
        now: Current moment in Europe/Lisbon.
        booked: Departures whose purchase already finished.
        retry_after: Earliest moment when a failed departure may be tried again.

    Returns:
        One row per schedule slot. A booked departure, or one inside the
        stop window, is replaced by the same slot next week. A departure
        waiting out its retry pause is not due before that pause ends.
    """
    planned = []
    for trip in load_trips(path):
        departure = next_departure(trip, now)
        while departure in booked or departure - now <= timedelta(minutes=trip.stop_minutes_before):
            departure = next_departure(trip, departure)
        sale_opens = opens_at(departure)
        if sale_opens < now:
            sale_opens = now
        attempt_at = retry_after.get(departure, sale_opens)
        if attempt_at < sale_opens:
            attempt_at = sale_opens
        planned.append((attempt_at, departure, trip))
    return planned


def _forget_past(booked: set[datetime], retry_after: dict[datetime, datetime], now: datetime) -> None:
    """Drop departures that the schedule can no longer select.

    Args:
        booked: Departures already purchased or skipped.
        retry_after: Earliest moment when a failed departure may be tried again.
        now: Current moment in Europe/Lisbon.
    """
    for departure in list(booked):
        if departure <= now:
            booked.remove(departure)
    for departure in list(retry_after):
        if departure <= now:
            del retry_after[departure]


def _trip_line(trip: Trip, departure: datetime) -> str:
    """Return the route and departure shown in a notice.

    Args:
        trip: Scheduled origin, destination, and weekday.
        departure: This occurrence in Europe/Lisbon.

    Returns:
        Origin, destination, travel date, and departure time.
    """
    return (
        f"{trip.origin} → {trip.destination}, "
        f"{travel_date(departure)} в {departure:%H:%M}"
    )


def _report(text: str) -> None:
    """Print a notice and send the same text to Telegram.

    Args:
        text: Notice body.
    """
    print(f"{text}\n")
    notify(text)


def _close(booked: set[datetime], retry_after: dict[datetime, datetime], departure: datetime) -> None:
    """Remember a departure that must not be tried again this week.

    Args:
        booked: Departures already purchased or skipped.
        retry_after: Earliest moment when a failed departure may be tried again.
        departure: Train departure to close.
    """
    booked.add(departure)
    retry_after.pop(departure, None)


def _pause(path: str, retry_after: dict[datetime, datetime], departure: datetime) -> None:
    """Set the next attempt for a departure that failed.

    Args:
        path: Path to the schedule JSON file.
        retry_after: Earliest moment when a failed departure may be tried again.
        departure: Train departure to retry.
    """
    retry_after[departure] = datetime.now(LISBON) + _retry_delay(path)


def _retry_delay(path: str) -> timedelta:
    """Return how long a failed departure waits before another attempt.

    Args:
        path: Path to the schedule JSON file.
    """
    with open(path, encoding="utf-8") as schedule_file:
        minutes = json.load(schedule_file)["check_interval_minutes"]
    return timedelta(minutes=minutes)


def run(path: str) -> None:
    """Book each upcoming trip from the schedule, one at a time.

    The terminal and Telegram use the same sentence for each outcome. A retry
    of the same departure is printed only. The failed departure waits out its
    retry pause, and another trip can be booked during that wait.

    Args:
        path: Path to the schedule JSON file.

    Raises:
        SystemExit: The schedule file contains no trips.
    """
    booked: set[datetime] = set()
    retry_after: dict[datetime, datetime] = {}
    notified: dict[tuple[datetime, str], datetime] = {}
    while True:
        now = datetime.now(LISBON)
        _forget_past(booked, retry_after, now)
        forget_notices(notified, now)
        planned = _upcoming(path, now, booked, retry_after)
        if not planned:
            raise SystemExit("В расписании нет рейсов.")
        planned.sort(key=lambda item: item[0])
        attempt_at, departure, trip = planned[0]
        line = _trip_line(trip, departure)
        if departure in retry_after:
            print(f"Повтор попытки бронирования: {line}. Следующая попытка {attempt_at:%Y-%m-%d %H:%M}.\n")
        else:
            _report(
                f"Следующее бронирование: {line}.\n"
                f"Продажа открывается {opens_at(departure):%Y-%m-%d %H:%M}.\n"
                f"Процесс бронирования будет начат {attempt_at:%Y-%m-%d %H:%M}."
            )
        wait_until(attempt_at)
        if departure not in retry_after:
            _report(f"Бронирование началось: {line}.")
        try:
            purchased = book(
                travel_date(departure),
                STATIONS[trip.origin],
                STATIONS[trip.destination],
                departure.strftime("%H:%M"),
            )
        except (Exception, SystemExit):
            traceback.print_exc()
            text = f"Попытка сорвалась: {line}. Повторим позже."
            print(f"{text}\n")
            notify_hourly(notified, departure, "failed", text)
            _pause(path, retry_after, departure)
            continue
        if purchased is None:
            _close(booked, retry_after, departure)
            _report(f"Поезда нет в расписании: {line}. Попытка пропущена.")
            continue
        if purchased:
            _close(booked, retry_after, departure)
            _report(f"Куплено: {line}.")
            continue
        text = f"Мест нет: {line}. Повторим позже."
        print(f"{text}\n")
        notify_hourly(notified, departure, "no-seats", text)
        _pause(path, retry_after, departure)


if __name__ == "__main__":
    run("schedule.json")
