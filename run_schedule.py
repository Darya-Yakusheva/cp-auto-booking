"""
Wait for each scheduled CP trip and book it when its sale opens.

The travel date is the next matching weekday. A completed purchase is
kept in memory, so that same departure is not booked again.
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


def _upcoming(path: str, now: datetime, booked: set[datetime]) -> list[tuple[datetime, datetime, Trip]]:
    """Return sale opening, departure, and trip for each unbooked train.

    Args:
        path: Path to the schedule JSON file.
        now: Current moment in Europe/Lisbon.
        booked: Departures whose purchase already finished.

    Returns:
        One row per schedule slot. A booked departure, or one inside the
        stop window, is replaced by the same slot next week.
    """
    planned = []
    for trip in load_trips(path):
        departure = next_departure(trip, now)
        while departure in booked or departure - now <= timedelta(minutes=trip.stop_minutes_before):
            departure = next_departure(trip, departure)
        sale_opens = opens_at(departure)
        if sale_opens < now:
            sale_opens = now
        planned.append((sale_opens, departure, trip))
    return planned


def _pause(path: str) -> None:
    """Wait the schedule's retry interval.

    Args:
        path: Path to the schedule JSON file.
    """
    with open(path, encoding="utf-8") as schedule_file:
        minutes = json.load(schedule_file)["check_interval_minutes"]
    time.sleep(minutes * 60)


def run(path: str = "schedule.json") -> None:
    """Book each upcoming trip from the schedule, one at a time.

    A no-seat page and a missing success page are already reported by the
    booking step. Any other failure is printed here, then the same trip is
    retried after the schedule pause.

    Args:
        path: Path to the schedule JSON file.
    """
    booked: set[datetime] = set()
    while True:
        now = datetime.now(LISBON)
        planned = _upcoming(path, now, booked)
        planned.sort(key=lambda item: item[0])
        sale_opens, departure, trip = planned[0]
        print(
            f"Продажа открывается {sale_opens:%Y-%m-%d %H:%M}, "
            f"поезд {travel_date(departure)} {departure:%H:%M} "
            f"{trip.origin} → {trip.destination}."
        )
        wait_until(sale_opens)
        try:
            purchased = book(
                travel_date(departure),
                STATIONS[trip.origin],
                STATIONS[trip.destination],
                departure.strftime("%H:%M"),
            )
        except (Exception, SystemExit):
            traceback.print_exc()
            print("Попытка сорвалась. Повтор через паузу из расписания.")
            _pause(path)
            continue
        if purchased is None:
            print(
                f"Поезда {departure:%H:%M} нет в расписании на {travel_date(departure)}. "
                "Попытка пропущена."
            )
            booked.add(departure)
            continue
        if purchased:
            booked.add(departure)
            print(f"Куплено. Этот отъезд убран из очереди: {travel_date(departure)} {departure:%H:%M}.")
            continue
        print("Мест нет. Повтор через паузу из расписания.")
        _pause(path)


if __name__ == "__main__":
    run()
