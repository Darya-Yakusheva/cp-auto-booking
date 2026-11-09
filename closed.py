"""
Remember departures that must not be booked again.

The scheduler stores them in a JSON file so a restart, including a new
Docker container with the file mounted, keeps the same closed departures.
"""

import json
import os
import threading
from datetime import datetime

from trips import LISBON

_closed_wake = threading.Event()
"""Event: Set when a departure has just been saved, so a waiting scheduler can wake."""

_file_lock = threading.Lock()
"""Lock: One read-and-write of the closed file at a time."""


def wake_closed_wait() -> None:
    """Wake a scheduler that is waiting for a newly closed departure."""
    _closed_wake.set()


def wait_closed_wake(seconds: float) -> None:
    """Sleep until a departure is closed or the timeout ends.

    Args:
        seconds: Longest sleep. A non-positive value returns immediately.
    """
    if seconds > 0:
        _closed_wake.wait(seconds)


def clear_closed_wake() -> None:
    """Forget a wake that the scheduler has already handled."""
    _closed_wake.clear()


def load_closed(path: str) -> dict[datetime, str]:
    """Return departures that must not be booked again.

    Args:
        path: Path to the closed JSON file. A missing file starts empty.

    Returns:
        Departure moments in Europe/Lisbon mapped to the reason they were closed.

    Raises:
        SystemExit: The file exists but is not a map of datetimes to reasons.
    """
    if not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as closed_file:
            saved = json.load(closed_file)
    except (OSError, json.JSONDecodeError) as error:
        raise SystemExit(f"Не удалось прочитать {path}: {error}") from error
    if not isinstance(saved, dict):
        raise SystemExit(f"Файл {path} должен содержать объект с отъездами.")
    closed: dict[datetime, str] = {}
    for raw_departure, reason in saved.items():
        if not isinstance(reason, str):
            raise SystemExit(f"Файл {path} содержит неверную причину для {raw_departure}.")
        try:
            departure = datetime.fromisoformat(raw_departure).astimezone(LISBON)
        except (TypeError, ValueError):
            raise SystemExit(f"Файл {path} содержит неверную дату {raw_departure}.") from None
        closed[departure] = reason
    return closed


def save_closed(path: str, closed: dict[datetime, str]) -> None:
    """Write departures that must not be booked again.

    Args:
        path: Path to the closed JSON file.
        closed: Departure moments mapped to the reason they were closed.

    Raises:
        SystemExit: The file cannot be written.
    """
    payload = {
        departure.isoformat(): reason
        for departure, reason in sorted(closed.items())
    }
    temporary = f"{path}.tmp"
    try:
        with open(temporary, "w", encoding="utf-8") as closed_file:
            json.dump(payload, closed_file, ensure_ascii=False, indent=2)
            closed_file.write("\n")
            closed_file.flush()
            os.fsync(closed_file.fileno())
        os.replace(temporary, path)
    except OSError as error:
        raise SystemExit(f"Не удалось записать {path}: {error}") from error


def drop_past(closed: dict[datetime, str], now: datetime, path: str) -> None:
    """Remove departures that have already left.

    The file is read again under the lock before the write, so a skip saved
    by the other thread is kept. closed is then replaced with the saved
    departures, including when nothing was old enough to remove.

    Args:
        closed: Departures that must not be booked again, with the reason.
        now: Current moment in Europe/Lisbon.
        path: Path to the closed JSON file.
    """
    with _file_lock:
        stored = load_closed(path)
        removed = False
        for departure in list(stored):
            if departure <= now:
                del stored[departure]
                removed = True
        if removed:
            save_closed(path, stored)
    closed.clear()
    closed.update(stored)


def remember(closed: dict[datetime, str], departure: datetime, reason: str, path: str) -> None:
    """Store a departure that must not be tried again.

    The file is read again under the lock before the write, so a reason
    saved by the other thread is kept. closed is then replaced with the
    saved departures.

    Args:
        closed: Departures that must not be booked again, with the reason.
        departure: Train departure to close.
        reason: Why this departure is closed, such as "purchased".
        path: Path to the closed JSON file.
    """
    departure = departure.astimezone(LISBON)
    with _file_lock:
        stored = load_closed(path)
        stored[departure] = reason
        save_closed(path, stored)
    closed.clear()
    closed.update(stored)
