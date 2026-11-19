"""
Read a prepared list of exact CP trains.

This is the laptop run for two passengers. So far it reads the list,
decides when a trip may be booked, remembers who is already bought,
can sleep until that moment, buy each remaining passenger, tell
Telegram which booking is next, and exit when nothing is left. The
weekly scheduler stays in run_schedule.py.
"""

import json
import os
import sys
import traceback
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta
from typing import Literal, NamedTuple

from book_once import load_account
from book_pair import buy_passenger, preview_two
from run_schedule import retry_notice, route_notice, wait_until
from telegram_bot import forget_notices, notify, notify_hourly
from trips import LISBON, STATIONS, opens_at

Passenger = Literal["person1", "person2"]
"""Literal: The passenger still waiting for a ticket."""


@dataclass(frozen=True)
class ExactTrip:
    """One train on a fixed date.

    Attributes:
        departure: Departure moment in Europe/Lisbon.
        origin: Station name, Porto or Lisbon.
        destination: Station name, Porto or Lisbon.
        stop_minutes_before: Minutes before departure when retries stop.
    """

    departure: datetime
    origin: str
    destination: str
    stop_minutes_before: int


def trip_key(trip: ExactTrip) -> str:
    """Return the state-file key for one train.

    Args:
        trip: Fixed departure read from the trip list.

    Returns:
        Date, time, origin, and destination, separated by vertical bars.
        The sample train is 2026-12-01|06:45|Porto|Lisbon.
    """
    return (
        f"{trip.departure:%Y-%m-%d}|{trip.departure:%H:%M}"
        f"|{trip.origin}|{trip.destination}"
    )


def load_exact(path: str) -> tuple[list[ExactTrip], timedelta]:
    """Read the prepared trip list.

    Args:
        path: Path to the JSON file. It has stop_minutes_before,
            check_interval_minutes, and trips. Each trip has date as
            YYYY-MM-DD, departure as HH:MM, origin, and destination.

    Returns:
        The trips, then the pause between failed attempts. The pause is
        not used yet.

    Raises:
        SystemExit: The file cannot be read, a station is unknown, or the
            trip list is empty.
        KeyError: A required field is missing.
        ValueError: A date or a clock time is not in the expected form.
    """
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError) as error:
        raise SystemExit(f"Не удалось прочитать {path}: {error}") from error
    stop = int(data["stop_minutes_before"])
    pause = timedelta(minutes=int(data["check_interval_minutes"]))
    trips: list[ExactTrip] = []
    for item in data["trips"]:
        day = date.fromisoformat(item["date"])
        departure_clock = time.fromisoformat(item["departure"])
        origin = item["origin"]
        destination = item["destination"]
        if origin not in STATIONS or destination not in STATIONS:
            raise SystemExit(f"Неизвестная станция: {origin} или {destination}.")
        trips.append(
            ExactTrip(
                departure=datetime.combine(day, departure_clock, tzinfo=LISBON),
                origin=origin,
                destination=destination,
                stop_minutes_before=stop,
            )
        )
    if not trips:
        raise SystemExit("В списке нет поездок.")
    return trips, pause


def attempt_at(trip: ExactTrip, now: datetime) -> datetime | None:
    """Return when this trip may be booked.

    Sale opens 23 hours, 59 minutes, and 30 seconds before departure, the
    same moment the weekly scheduler uses. Retries stop
    stop_minutes_before the train leaves.

    Args:
        trip: One fixed departure.
        now: Current moment. Compared in Europe/Lisbon.

    Returns:
        The sale opening when it is still ahead, or now when the sale is
        already open. None when the stop window has been reached and the
        trip must not be tried.
    """
    now = now.astimezone(LISBON)
    if now >= trip.departure - timedelta(minutes=trip.stop_minutes_before):
        return None
    opening = opens_at(trip.departure)
    if now < opening:
        return opening
    return now


@dataclass
class TripRecord:
    """What has already been bought for one train.

    Attributes:
        person1: open, purchased, or unconfirmed. unconfirmed is not bought
            again.
        person2: open, purchased, or unconfirmed. unconfirmed is not bought
            again.
        carriage: Carriage label saved for person 1. Empty until a seat is
            chosen.
        first: Person 1's seat number.
        second: Seat number left for person 2. Empty when person 1 sat alone.
        closed: Empty while the trip can still be tried. missing or stopped
            when it cannot.
    """

    person1: str = "open"
    person2: str = "open"
    carriage: str = ""
    first: str = ""
    second: str = ""
    closed: str = ""


def load_state(path: str) -> dict[str, TripRecord]:
    """Read purchase progress.

    Args:
        path: Path to the state JSON file. A missing file starts empty.

    Returns:
        Trip keys mapped to their progress.

    Raises:
        SystemExit: The file exists but is not a JSON object of records.
    """
    if not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as handle:
            saved = json.load(handle)
    except (OSError, json.JSONDecodeError) as error:
        raise SystemExit(f"Не удалось прочитать {path}: {error}") from error
    if not isinstance(saved, dict):
        raise SystemExit(f"Файл {path} должен содержать объект с поездками.")
    records: dict[str, TripRecord] = {}
    for key, raw in saved.items():
        if not isinstance(raw, dict):
            raise SystemExit(f"Файл {path} содержит неверную запись {key}.")
        records[key] = TripRecord(
            person1=str(raw.get("person1", "open")),
            person2=str(raw.get("person2", "open")),
            carriage=str(raw.get("carriage", "")),
            first=str(raw.get("first", "")),
            second=str(raw.get("second", "")),
            closed=str(raw.get("closed", "")),
        )
    return records


def save_state(path: str, records: dict[str, TripRecord]) -> None:
    """Write purchase progress so a restart keeps it.

    Args:
        path: Path to the state JSON file.
        records: Trip keys mapped to their progress.

    Raises:
        SystemExit: The file cannot be written.
    """
    payload = {key: asdict(records[key]) for key in sorted(records)}
    temporary = f"{path}.tmp"
    try:
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except OSError as error:
        raise SystemExit(f"Не удалось записать {path}: {error}") from error


def next_passenger(record: TripRecord) -> Passenger | None:
    """Return who still needs a ticket.

    Args:
        record: Progress for one train.

    Returns:
        person1 when that ticket is not bought yet. person2 when person 1
        is purchased or left unconfirmed and person 2 is still open.
        None when person 2 is purchased or left unconfirmed, or the trip
        is closed. Neither passenger is returned again after purchased
        or unconfirmed.
    """
    if record.closed:
        return None
    if record.person1 not in ("purchased", "unconfirmed"):
        return "person1"
    if record.person2 in ("purchased", "unconfirmed"):
        return None
    return "person2"


class NextStep(NamedTuple):
    """The earliest booking that is still allowed.

    Attributes:
        when: Moment in Europe/Lisbon when the attempt may start.
        key: State-file key of that train.
        passenger: person1 or person2.
        trip: The train itself.
    """

    when: datetime
    key: str
    passenger: Passenger
    trip: ExactTrip


def next_step(
    trips: list[ExactTrip],
    records: dict[str, TripRecord],
    now: datetime,
    retry_after: dict[str, datetime] | None = None,
) -> NextStep | None:
    """Choose the earliest trip that still needs a passenger.

    Args:
        trips: Trains read from the list.
        records: Progress keyed by trip_key. A missing key means nobody
            has been bought for that train.
        now: Current moment. Compared in Europe/Lisbon.
        retry_after: Earliest moment when a failed trip may be tried again,
            keyed by trip_key. A missing key can be tried as soon as the
            sale is open.

    Returns:
        The trip, its key, the passenger, and when the attempt may start.
        None when every trip is finished or inside the stop window.
        This function does not wait and does not buy.
    """
    waiting = retry_after or {}
    chosen: NextStep | None = None
    for trip in trips:
        key = trip_key(trip)
        passenger = next_passenger(records.get(key, TripRecord()))
        if passenger is None:
            continue
        when = attempt_at(trip, now)
        if when is None:
            continue
        held = waiting.get(key)
        if held is not None and held > when:
            when = held
        if chosen is None or when < chosen.when:
            chosen = NextStep(when, key, passenger, trip)
    return chosen


def next_booking_text(
    trips: list[ExactTrip],
    records: dict[str, TripRecord],
    now: datetime,
    retry_after: dict[str, datetime] | None = None,
) -> str:
    """Describe the earliest booking that is still waiting.

    Args:
        trips: Trains read from the list.
        records: Progress keyed by trip_key.
        now: Current moment. Compared in Europe/Lisbon.
        retry_after: Earliest moment when a failed trip may be tried again,
            keyed by trip_key.

    Returns:
        The next passenger, route, and start time. When nothing is left,
        the sentence that every pair booking is done.
    """
    step = next_step(trips, records, now, retry_after)
    if step is None:
        return "Все парные бронирования оформлены."
    who = "пассажир 1" if step.passenger == "person1" else "пассажир 2"
    route = (
        f"{step.trip.origin} → {step.trip.destination}, "
        f"{step.trip.departure:%Y-%m-%d} в {step.trip.departure:%H:%M}"
    )
    if step.when <= now:
        moment = "Можно покупать сейчас."
    else:
        moment = f"Начнётся {step.when:%Y-%m-%d %H:%M}."
    return f"Ближайшее бронирование: {who}, {route}. {moment}"


def report_next(
    trips: list[ExactTrip],
    records: dict[str, TripRecord],
    retry_after: dict[str, datetime] | None = None,
) -> None:
    """Print the next booking and send the same text to Telegram.

    Args:
        trips: Trains read from the list.
        records: Progress keyed by trip_key.
        retry_after: Earliest moment when a failed trip may be tried again,
            keyed by trip_key.
    """
    text = next_booking_text(trips, records, datetime.now(LISBON), retry_after)
    print(f"{text}\n")
    notify(text)


def _step_line(step: NextStep) -> str:
    """Return the passenger and route shown in a notice.

    Args:
        step: The trip and the passenger this notice is about.

    Returns:
        The passenger, then the same route line the weekly scheduler uses.
    """
    who = "пассажир 1" if step.passenger == "person1" else "пассажир 2"
    return f"{who}, {route_notice(step.trip.origin, step.trip.destination, step.trip.departure)}"


def announce_next(trips: list[ExactTrip], records: dict[str, TripRecord]) -> NextStep | None:
    """Tell Telegram about the earliest step, then wait until it is due.

    One call handles one step. It does not loop, open a browser, or buy.

    Args:
        trips: Trains read from the list.
        records: Progress keyed by trip_key.

    Returns:
        The step that became due, or None when nothing is left to book.
    """
    step = next_step(trips, records, datetime.now(LISBON))
    report_next(trips, records)
    if step is None:
        return None
    who = "пассажира 1" if step.passenger == "person1" else "пассажира 2"
    wait_until(step.when)
    print(f"Пора покупать {who}: {step.key}.\n")
    return step


def preview(path: str) -> None:
    """Open visible browsers for the first trip and stop before payment.

    Args:
        path: Path to the trip list JSON file. Only the first trip is shown.
            Its sale must already be open, or the site will not show seats.
    """
    trip = load_exact(path)[0][0]
    print(
        f"Просмотр без покупки: {trip_key(trip)}.\n"
        "Оплата и Confirmar не будут нажаты.\n"
    )
    preview_two(
        load_account("CP_LOGIN", "CP_PASSWORD", "CP_CARD"),
        load_account("CP_LOGIN_2", "CP_PASSWORD_2", "CP_CARD_2"),
        trip.departure.date().isoformat(),
        STATIONS[trip.origin],
        STATIONS[trip.destination],
        trip.departure.strftime("%H:%M"),
    )


def _buy_one(step: NextStep, record: TripRecord) -> str:
    """Buy the passenger named by one step and update that trip's record.

    Args:
        step: The trip and the passenger to buy now.
        record: Progress for that trip. Person 1's carriage and seat
            numbers are written here before the function returns.

    Returns:
        purchased, unconfirmed, or no-seats from the site. Person 2 with
        no saved neighbor searches for any free seat.
    """
    trip = step.trip
    start_date = trip.departure.date().isoformat()
    origin = STATIONS[trip.origin]
    destination = STATIONS[trip.destination]
    clock = trip.departure.strftime("%H:%M")
    if step.passenger == "person1":
        status, pair = buy_passenger(
            load_account("CP_LOGIN", "CP_PASSWORD", "CP_CARD"),
            start_date,
            origin,
            destination,
            clock,
        )
        if pair is not None:
            record.carriage = pair.carriage
            record.first = pair.first.number
            record.second = pair.second.number
        if status == "purchased":
            record.person1 = "purchased"
        elif status == "unconfirmed":
            record.person1 = "unconfirmed"
        return status
    if record.second:
        status, _pair = buy_passenger(
            load_account("CP_LOGIN_2", "CP_PASSWORD_2", "CP_CARD_2"),
            start_date,
            origin,
            destination,
            clock,
            record.carriage,
            record.second,
        )
    else:
        status, _pair = buy_passenger(
            load_account("CP_LOGIN_2", "CP_PASSWORD_2", "CP_CARD_2"),
            start_date,
            origin,
            destination,
            clock,
            alone=True,
        )
    if status == "purchased":
        record.person2 = "purchased"
    elif status == "unconfirmed":
        record.person2 = "unconfirmed"
    return status


def _schedule_retry(
    step: NextStep,
    pause: timedelta,
    retry_after: dict[str, datetime],
    notified: dict[tuple[datetime, str], datetime],
    kind: str,
) -> None:
    """Set when this trip is tried again and print that moment.

    Args:
        step: The trip and the passenger that was not bought.
        pause: Time before the next attempt. Zero starts it as soon as
            this one ends. The check interval is used after sem-lugares.
        retry_after: Earliest moment when a failed trip may be tried again,
            keyed by trip_key. This function writes the next moment.
        notified: Last time each departure and notice kind was sent.
        kind: failed or no-seats. no-seats means CP showed sem-lugares.
    """
    moment = datetime.now(LISBON) + pause
    retry_after[step.key] = moment
    reason = "sem-lugares" if kind == "no-seats" else ""
    text = retry_notice(kind, _step_line(step), moment, reason)
    print(f"{text}\n")
    notify_hourly(notified, step.trip.departure, kind, text)


def buy(path: str) -> None:
    """Buy every remaining passenger, then exit.

    The nearest booking is announced first. After each purchased ticket
    the following one is announced. When nothing is left, that message
    says every pair booking is done and this function returns. sem-lugares
    waits check_interval_minutes. Any other attempt that did not buy a
    ticket is tried again as soon as the browser closes. The retry itself
    is only printed. Telegram hears that sentence at most once an hour, as
    the weekly scheduler does. A passenger left unconfirmed is not tried
    again. Saved progress is kept, so a restart does not buy person 1 twice.

    Args:
        path: Path to the trip list JSON file.
    """
    trips, pause = load_exact(path)
    state_path = os.getenv("TOGETHER_STATE_PATH", "together_state.json")
    records = load_state(state_path)
    retry_after: dict[str, datetime] = {}
    notified: dict[tuple[datetime, str], datetime] = {}
    report_next(trips, records, retry_after)
    while True:
        now = datetime.now(LISBON)
        forget_notices(notified, now)
        step = next_step(trips, records, now, retry_after)
        if step is None:
            print("Скрипт завершён.\n")
            return
        record = records.setdefault(step.key, TripRecord())
        if step.when > now:
            if retry_after.get(step.key) != step.when:
                print(f"Продажа откроется {step.when:%Y-%m-%d %H:%M}. Жду.\n")
            wait_until(step.when)
        if attempt_at(step.trip, datetime.now(LISBON)) is None:
            print(f"Время повторов вышло: {step.key}.\n")
            record.closed = "stopped"
            retry_after.pop(step.key, None)
            save_state(state_path, records)
            report_next(trips, records, retry_after)
            continue
        try:
            status = _buy_one(step, record)
        except SystemExit as error:
            if str(error).startswith("В .env нет"):
                raise
            traceback.print_exc()
            _schedule_retry(step, timedelta(0), retry_after, notified, "failed")
            save_state(state_path, records)
            continue
        except Exception:
            traceback.print_exc()
            _schedule_retry(step, timedelta(0), retry_after, notified, "failed")
            save_state(state_path, records)
            continue
        save_state(state_path, records)
        if status == "purchased":
            retry_after.pop(step.key, None)
            who = "1" if step.passenger == "person1" else "2"
            print(f"Пассажир {who} куплен: {step.key}.\n")
            report_next(trips, records, retry_after)
            continue
        if status == "unconfirmed":
            if step.passenger == "person1":
                text = (
                    f"Confirmar нажат, страница успеха не открылась: {_step_line(step)}. "
                    "Пассажир 1 повторно не покупается. Покупаем пассажира 2."
                )
            else:
                text = (
                    f"Confirmar нажат, страница успеха не открылась: {_step_line(step)}. "
                    "Повтора не будет."
                )
            print(f"{text}\n")
            notify(text)
            report_next(trips, records, retry_after)
            continue
        if status == "no-seats":
            _schedule_retry(step, pause, retry_after, notified, "no-seats")
            continue
        _schedule_retry(step, timedelta(0), retry_after, notified, "failed")


def main() -> None:
    """Preview the seats or buy every remaining pair ticket, then exit.

    Preview: python run_together.py --preview together.json
    Buy: python run_together.py --buy together.json
    """
    if len(sys.argv) != 3 or sys.argv[1] not in ("--preview", "--buy"):
        raise SystemExit(
            "Просмотр: python run_together.py --preview together.json\n"
            "Покупка: python run_together.py --buy together.json"
        )
    if sys.argv[1] == "--preview":
        preview(sys.argv[2])
        return
    buy(sys.argv[2])


if __name__ == "__main__":
    main()
