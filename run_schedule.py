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


def _retry_delay(path: str) -> timedelta:
    """Return how long a failed departure waits before another attempt.

    Args:
        path: Path to the schedule JSON file.
    """
    with open(path, encoding="utf-8") as schedule_file:
        minutes = json.load(schedule_file)["check_interval_minutes"]
    return timedelta(minutes=minutes)


def run(path: str = "schedule.json") -> None:
    """Book each upcoming trip from the schedule, one at a time.

    A no-seat page and a missing success page are already reported by the
    booking step. Any other failure is printed here. The failed departure
    waits out its retry pause, and another trip can be booked during that wait.

    Args:
        path: Path to the schedule JSON file.

    Raises:
        SystemExit: The schedule file contains no trips.
    """
    booked: set[datetime] = set()
    retry_after: dict[datetime, datetime] = {}
    while True:
        now = datetime.now(LISBON)
        _forget_past(booked, retry_after, now)
        planned = _upcoming(path, now, booked, retry_after)
        if not planned:
            raise SystemExit("В расписании нет рейсов.")
        planned.sort(key=lambda item: item[0])
        attempt_at, departure, trip = planned[0]
        print(
            f"Следующее бронирование: поезд {trip.origin} → {trip.destination}, "
            f"{travel_date(departure)} в {departure:%H:%M}." + "\n"
        )
        if departure in retry_after:
            print(f"Повтор попытки бронирования {attempt_at:%Y-%m-%d %H:%M}." + "\n")
        else:
            print(f"Продажа открывается {opens_at(departure):%Y-%m-%d %H:%M}.")
            print(f"Процесс бронирования будет начат {attempt_at:%Y-%m-%d %H:%M}." + "\n")
        wait_until(attempt_at)
        try:
            purchased = book(
                travel_date(departure),
                STATIONS[trip.origin],
                STATIONS[trip.destination],
                departure.strftime("%H:%M"),
            )
        except (Exception, SystemExit):
            traceback.print_exc()
            print("Попытка сорвалась. Повтор после паузы из расписания." + "\n")
            retry_after[departure] = datetime.now(LISBON) + _retry_delay(path)
            continue
        if purchased is None:
            print(
                f"Поезда в {departure:%H:%M} нет в расписании на {travel_date(departure)}. "
                "Попытка пропущена." + "\n"
            )
            booked.add(departure)
            retry_after.pop(departure, None)
            continue
        if purchased:
            booked.add(departure)
            retry_after.pop(departure, None)
            print(
                f"Куплено. Этот отъезд убран из очереди: "
                f"{trip.origin} → {trip.destination} {travel_date(departure)} в {departure:%H:%M}."
                + "\n"
            )
            continue
        print("Мест нет. Повтор после паузы из расписания." + "\n")
        retry_after[departure] = datetime.now(LISBON) + _retry_delay(path)


if __name__ == "__main__":
    run()
