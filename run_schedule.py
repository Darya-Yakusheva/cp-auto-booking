"""
Wait for each scheduled CP trip and book it when its sale opens.

The travel date is the next matching weekday. A closed departure is kept
in closed.json until that train has left, so a restart does not book it again.
"""

import os
import signal
import threading
import time
import traceback
from datetime import datetime, timedelta
from types import FrameType
from typing import Literal

from dotenv import load_dotenv

from book_once import book
from closed import clear_closed_wake, drop_past, load_closed, remember, wait_closed_wake
from telegram_bot import forget_notices, listen_schedule, load_once, notify_hourly, report
from trips import (
    LISBON,
    STATIONS,
    Trip,
    load_trips,
    moment_text,
    next_departure,
    opens_at,
    retry_delay,
    schedule_notice,
    travel_date,
)

load_dotenv()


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


def _skipped_while_waiting(
    attempt_at: datetime,
    departure: datetime,
    closed: dict[datetime, str],
    closed_path: str,
    schedule_path: str,
) -> bool:
    """Wait until the attempt, unless this departure was closed while waiting.

    The wait sleeps until the attempt. A skip or a saved one-off trip wakes
    it at once, and the closed file is read then. The file is also read
    once when the attempt time arrives. Every read replaces closed, so a
    skip of another departure is kept for the following loop. A one-off
    whose sale starts before this attempt ends the wait so the queue can
    be read again.

    Args:
        attempt_at: When this booking may start.
        departure: Train departure that is about to be booked.
        closed: Departures that must not be booked again, with the reason.
            Replaced with the file contents on every read.
        closed_path: Path to the closed JSON file.
        schedule_path: Path to the schedule JSON file. Its stop window
            decides which one-off trips are still bookable.

    Returns:
        True when this departure is closed, or a one-off trip should be
        booked before this attempt.

    Raises:
        SystemExit: The closed file or the one-off file exists but cannot
            be read.
    """
    while True:
        remaining = (attempt_at - datetime.now(LISBON)).total_seconds()
        if remaining > 0:
            wait_closed_wake(remaining)
            clear_closed_wake()
        fresh = load_closed(closed_path)
        closed.clear()
        closed.update(fresh)
        if departure in closed:
            return True
        now = datetime.now(LISBON)
        if (attempt_at - now).total_seconds() <= 0:
            return False
        weekly = load_trips(schedule_path)
        stop = weekly[0].stop_minutes_before if weekly else 0
        for once_at, _origin, _destination in load_once(os.getenv("ONCE_PATH", "once.json")):
            if once_at <= now or once_at in closed:
                continue
            if once_at - now <= timedelta(minutes=stop):
                continue
            sale_opens = opens_at(once_at)
            if sale_opens < now:
                sale_opens = now
            if sale_opens < attempt_at:
                return True


def _skipped_during_attempt(
    departure: datetime,
    closed: dict[datetime, str],
    closed_path: str,
) -> bool:
    """Reload closed departures after an attempt that did not buy a ticket.

    A skip pressed while the website was open is already in the file. This
    departure is not tried again. The script keeps running and can book
    another trip.

    Args:
        departure: Train departure whose attempt just failed.
        closed: Departures that must not be booked again, with the reason.
            Replaced with the file contents.
        closed_path: Path to the closed JSON file.

    Returns:
        True when this departure is closed and its retry must not start.

    Raises:
        SystemExit: The closed file exists but cannot be read.
    """
    clear_closed_wake()
    fresh = load_closed(closed_path)
    closed.clear()
    closed.update(fresh)
    return departure in closed


def _upcoming(
    path: str,
    now: datetime,
    closed: dict[datetime, str],
    retry_after: dict[datetime, datetime],
) -> list[tuple[datetime, datetime, Trip]]:
    """Return the next attempt, departure, and trip for each open train.

    Args:
        path: Path to the schedule JSON file.
        now: Current moment in Europe/Lisbon.
        closed: Departures that must not be booked again, with the reason.
        retry_after: Earliest moment when a failed departure may be tried again.

    Returns:
        One row per schedule slot, then one row per saved one-off trip
        that can still be booked. A closed weekly departure, or one inside
        the stop window, is replaced by the same slot next week. A one-off
        in that state is left out and is not moved to next week. A
        departure waiting out its retry pause is not due before that pause
        ends.
    """
    planned = []
    weekly = load_trips(path)
    for trip in weekly:
        departure = next_departure(trip, now)
        while departure in closed or departure - now <= timedelta(minutes=trip.stop_minutes_before):
            departure = next_departure(trip, departure)
        sale_opens = opens_at(departure)
        if sale_opens < now:
            sale_opens = now
        attempt_at = retry_after.get(departure, sale_opens)
        if attempt_at < sale_opens:
            attempt_at = sale_opens
        planned.append((attempt_at, departure, trip))
    stop = weekly[0].stop_minutes_before if weekly else 0
    for departure, origin, destination in load_once(os.getenv("ONCE_PATH", "once.json")):
        if departure <= now or departure in closed:
            continue
        if departure - now <= timedelta(minutes=stop):
            continue
        if any(
            item[1] == departure and item[2].origin == origin and item[2].destination == destination
            for item in planned
        ):
            continue
        sale_opens = opens_at(departure)
        if sale_opens < now:
            sale_opens = now
        attempt_at = retry_after.get(departure, sale_opens)
        if attempt_at < sale_opens:
            attempt_at = sale_opens
        planned.append((
            attempt_at,
            departure,
            Trip(
                weekday=departure.weekday(),
                origin=origin,
                destination=destination,
                departure=departure.time().replace(microsecond=0),
                stop_minutes_before=stop,
            ),
        ))
    return planned


def _forget_past(
    closed: dict[datetime, str],
    retry_after: dict[datetime, datetime],
    now: datetime,
    closed_path: str,
) -> None:
    """Drop departures that the schedule can no longer select.

    Args:
        closed: Departures that must not be booked again, with the reason.
        retry_after: Earliest moment when a failed departure may be tried again.
        now: Current moment in Europe/Lisbon.
        closed_path: Path to the closed JSON file.
    """
    drop_past(closed, now, closed_path)
    for departure in list(retry_after):
        if departure <= now:
            del retry_after[departure]


def route_notice(origin: str, destination: str, departure: datetime) -> str:
    """Return the route and departure shown in a notice.

    Args:
        origin: Station name, such as Porto Campanhã.
        destination: Station name, such as Lisboa Santa Apolónia.
        departure: This occurrence in Europe/Lisbon.

    Returns:
        Origin, destination, weekday, travel date, and departure time.
    """
    return f"{origin} → {destination}, {moment_text(departure)}"


def retry_decision(outcome: str) -> tuple[bool, Literal["failed", "no-seats"], str]:
    """Decide the pause and the notice for one failed attempt.

    Args:
        outcome: failed when the attempt raised. sem-lugares when CP
            opened that page. Any other value is a no-seat result.

    Returns:
        Whether the next attempt starts at once, the notice kind, and
        the reason for retry_notice. Only sem-lugares waits out
        check_interval_minutes.
    """
    if outcome == "failed":
        return True, "failed", ""
    if outcome == "sem-lugares":
        return False, "no-seats", "sem-lugares"
    return True, "no-seats", outcome


def retry_notice(kind: str, line: str, when: datetime, reason: str = "") -> str:
    """Return the notice for an attempt that will be tried again.

    Confirmar without the success page is not a retry. The weekly run
    closes that departure, and person 1 of a pair is not bought again.

    Args:
        kind: failed or no-seats.
        line: Route text from route_notice, with a passenger when needed.
        when: Moment of the next attempt in Europe/Lisbon.
        reason: sem-lugares when CP opened that page. Any other reason,
            including a seat map with nothing left to save, stays a plain
            no-seat notice. Empty for a failed attempt.

    Returns:
        The reason and the next attempt time. Telegram receives it at most
        once an hour. The terminal prints it on every failed attempt.
    """
    if kind == "failed":
        head = "Попытка сорвалась"
    elif reason == "sem-lugares":
        head = "Мест нет (sem-lugares)"
    else:
        head = "Мест нет"
    return f"{head}: {line}. Следующая попытка {moment_text(when)}."


def _close(
    closed: dict[datetime, str],
    retry_after: dict[datetime, datetime],
    departure: datetime,
    reason: str,
    closed_path: str,
) -> None:
    """Remember a departure that must not be tried again this week.

    Args:
        closed: Departures that must not be booked again, with the reason.
        retry_after: Earliest moment when a failed departure may be tried again.
        departure: Train departure to close.
        reason: Why this departure is closed, such as "purchased".
        closed_path: Path to the closed JSON file.
    """
    remember(closed, departure, reason, closed_path)
    retry_after.pop(departure, None)


def _on_stop(signum: int, frame: FrameType | None) -> None:
    """Turn a stop signal into KeyboardInterrupt.

    Docker stop sends SIGTERM. Ctrl+C sends SIGINT. The default SIGTERM
    action ends the process before a notice can be sent.

    Args:
        signum: Signal number, SIGINT or SIGTERM.
        frame: Stack frame where the signal arrived.
    """
    raise KeyboardInterrupt


def _pause(
    path: str,
    retry_after: dict[datetime, datetime],
    departure: datetime,
    immediate: bool = False,
) -> datetime:
    """Set the next attempt for a departure that failed.

    Args:
        path: Path to the schedule JSON file.
        retry_after: Earliest moment when a failed departure may be tried again.
        departure: Train departure to retry.
        immediate: True starts the next attempt as soon as this one ends.
            False waits check_interval_minutes, which is used after the
            sem-lugares page.

    Returns:
        The moment stored for this departure.
    """
    moment = datetime.now(LISBON) if immediate else datetime.now(LISBON) + retry_delay(path)
    retry_after[departure] = moment
    return moment


def _schedule_retry(
    path: str,
    retry_after: dict[datetime, datetime],
    notified: dict[tuple[datetime, str], datetime],
    departure: datetime,
    line: str,
    outcome: str,
) -> None:
    """Set the next attempt and print it.

    The pause and the notice come from retry_decision. The check interval
    is used only after sem-lugares.

    Args:
        path: Path to the schedule JSON file.
        retry_after: Earliest moment when a failed departure may be tried again.
        notified: Last time each departure and notice kind was sent.
        departure: Train departure to retry.
        line: Route text shown in the notice.
        outcome: failed when the attempt raised. sem-lugares when CP
            opened that page. Any other value is a no-seat result.
    """
    immediate, kind, reason = retry_decision(outcome)
    when = _pause(path, retry_after, departure, immediate=immediate)
    text = retry_notice(kind, line, when, reason)
    print(f"{text}\n")
    notify_hourly(notified, departure, kind, text)


def run(path: str) -> None:
    """Book each upcoming trip from the schedule, one at a time.

    Closed departures are read from CLOSED_PATH, or from closed.json beside
    the process. A restart keeps them. The terminal and Telegram use the same
    sentence for each outcome. A retry of the same departure is printed only.
    A sem-lugares result waits out the retry pause, and another trip can be
    booked during that wait. Any other failed attempt starts again as soon
    as the browser closes. A departure skipped in Telegram wakes the wait
    and is not booked.     A skip during an attempt stops it before Confirmar and stops further
    tries of that departure. The script continues. Confirmar that was
    already pressed can still finish the purchase.

    Args:
        path: Path to the schedule JSON file.

    Raises:
        SystemExit: The schedule file contains no trips, or the closed file
            cannot be read or written.
    """
    closed_path = os.getenv("CLOSED_PATH", "closed.json")
    closed = load_closed(closed_path)
    retry_after: dict[datetime, datetime] = {}
    notified: dict[tuple[datetime, str], datetime] = {}
    while True:
        now = datetime.now(LISBON)
        _forget_past(closed, retry_after, now, closed_path)
        forget_notices(notified, now)
        planned = _upcoming(path, now, closed, retry_after)
        if not planned:
            raise SystemExit("В расписании нет рейсов.")
        planned.sort(key=lambda item: item[0])
        attempt_at, departure, trip = planned[0]
        line = route_notice(trip.origin, trip.destination, departure)
        if departure not in retry_after:
            report(
                f"Следующее бронирование: \n{line}.\n"
                f"Продажа открывается {moment_text(opens_at(departure))}.\n"
                f"Процесс бронирования будет начат {moment_text(attempt_at)}."
            )
        if _skipped_while_waiting(attempt_at, departure, closed, closed_path, path):
            if departure in closed:
                retry_after.pop(departure, None)
            continue
        if departure not in retry_after:
            report(f"Бронирование началось: {line}.")
        try:
            status, detail = book(
                travel_date(departure),
                STATIONS[trip.origin],
                STATIONS[trip.destination],
                departure.strftime("%H:%M"),
                lambda: _skipped_during_attempt(departure, closed, closed_path),
            )
        except (Exception, SystemExit):
            traceback.print_exc()
            if _skipped_during_attempt(departure, closed, closed_path):
                retry_after.pop(departure, None)
                continue
            _schedule_retry(path, retry_after, notified, departure, line, "failed")
            continue
        if status == "skipped":
            retry_after.pop(departure, None)
            print(f"Пропуск во время попытки: {line}. Подтверждение не нажато.\n")
            continue
        if status == "missing":
            _close(closed, retry_after, departure, "missing", closed_path)
            report(f"Поезда нет в расписании: {line}. Попытка пропущена.")
            continue
        if status == "purchased":
            _close(closed, retry_after, departure, "purchased", closed_path)
            report(f"Куплено: {line}.")
            continue
        if status == "unconfirmed":
            _close(closed, retry_after, departure, "unconfirmed", closed_path)
            report(
                f"Confirmar нажат, страница успеха не открылась: {line}.\n"
                f"{detail}\n"
                "Повтора не будет."
            )
            continue
        if _skipped_during_attempt(departure, closed, closed_path):
            retry_after.pop(departure, None)
            continue
        _schedule_retry(path, retry_after, notified, departure, line, detail)


def main() -> None:
    """Run the scheduler until it is stopped or it fails.

    A start notice is sent once. SIGINT and SIGTERM send a stop notice.
    Any other failure sends a crash notice and is raised again, so Docker
    can restart the container.
    """
    signal.signal(signal.SIGINT, _on_stop)
    signal.signal(signal.SIGTERM, _on_stop)
    threading.Thread(
        target=listen_schedule,
        args=(os.getenv("SCHEDULE_PATH", "schedule.json"),),
        daemon=True,
    ).start()
    report("Скрипт запущен.")
    schedule_path = os.getenv("SCHEDULE_PATH", "schedule.json")
    report(schedule_notice(schedule_path, load_closed(os.getenv("CLOSED_PATH", "closed.json")), datetime.now(LISBON)))
    try:
        run(os.getenv("SCHEDULE_PATH", "schedule.json"))
    except KeyboardInterrupt:
        report("Скрипт остановлен.")
    except SystemExit as error:
        report(str(error) or "Скрипт остановлен.")
        raise
    except Exception:
        traceback.print_exc()
        report("Скрипт упал.")
        raise


if __name__ == "__main__":
    main()
