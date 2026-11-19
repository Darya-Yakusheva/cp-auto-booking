"""
Choose two seats in one CP carriage.

The weekly booking still picks one seat in book_once.py. This module ranks
a pair. preview_two opens visible browsers for both passengers and saves
the seats, then stops. It does not open payment and does not press Confirmar.
"""

import traceback
from typing import NamedTuple

from playwright.sync_api import Page, sync_playwright

from book_once import (
    Account,
    _advance,
    _carriage_label,
    _faces_forward,
    _faces_other,
    _forward_is_inverted,
    _free_seat,
    _open_carriage,
    _open_named_carriage,
    _rank,
    _save_seat,
    _seat_choice,
    _seat_number,
    complete_payment,
    confirm_assigned_seat,
    open_seat_map,
)


class SeatSpot(NamedTuple):
    """One free seat and the place it occupies in a carriage.

    Attributes:
        row: Scroll-row index. Zero is the first window side.
        index: Position of this seat along that row, counting occupied seats.
        number: Seat number printed on the button.
        by_window: Whether this row is the first or last row of the map.
        faces_other: Whether the seat looks directly at another passenger.
        faces_forward: Whether the seat faces the direction of travel.
        has_socket: Whether the seat shows a power mark.
    """

    row: int
    index: int
    number: str
    by_window: bool
    faces_other: bool
    faces_forward: bool
    has_socket: bool


class SeatPair(NamedTuple):
    """Two seats in one carriage and the rank that selected them.

    Attributes:
        rank: Five numbers. A smaller tuple is a better pair. The first
            number is the preference step from the pair list.
        first: Seat kept for person 1.
        second: Seat left for person 2.
        carriage: Carriage label before the first comma, such as Carruagem 24.
            Empty when the pair was ranked without a page.
    """

    rank: tuple[int, int, int, int, int]
    first: SeatSpot
    second: SeatSpot
    carriage: str


def _person_one(left: SeatSpot, right: SeatSpot) -> tuple[SeatSpot, SeatSpot]:
    """Give person 1 the better seat of a pair.

    Args:
        left: One free seat.
        right: The other free seat.

    Returns:
        Person 1's seat, then person 2's seat. Not facing another passenger
        comes first, then a socket, then facing forward, then a window.
        Equal seats keep the earlier seat as person 1.
    """
    def key(spot: SeatSpot) -> tuple[bool, bool, bool, bool]:
        return (spot.faces_other, not spot.has_socket, not spot.faces_forward, not spot.by_window)

    if key(left) <= key(right):
        return left, right
    return right, left


def _pair_rank(first: SeatSpot, second: SeatSpot) -> tuple[int, int, int, int, int]:
    """Rank a pair. A smaller tuple is better.

    Args:
        first: Seat already assigned to person 1.
        second: Seat left for person 2.

    Returns:
        The preference step, then the tie breaks for that step. Step 0 is
        a side-by-side pair whose person-1 seat faces nobody. A next-row
        pair prefers a window row. The leftover step prefers a shorter
        row-plus-index distance, then a window for person 1. A socket and
        the direction of travel never change the step.
    """
    same_index = first.index == second.index
    same_row = first.row == second.row
    beside = abs(first.row - second.row) == 1
    side_by_side = same_index and beside and first.by_window != second.by_window
    across = same_index and beside and not first.by_window and not second.by_window
    next_along = same_row and abs(first.index - second.index) == 1
    faces = first.faces_other
    if side_by_side and not faces:
        step = 0
    elif across and not faces:
        step = 1
    elif side_by_side and faces:
        step = 2
    elif next_along and not faces:
        step = 3
    elif across and faces:
        step = 4
    elif next_along and faces:
        step = 5
    else:
        step = 6
    window = int(not first.by_window)
    distance = abs(first.row - second.row) + abs(first.index - second.index)
    socket = int(not first.has_socket)
    backward = int(not first.faces_forward)
    if step in (3, 5):
        return (step, window, socket, backward, distance)
    if step == 6:
        return (step, distance, window, socket, backward)
    return (step, socket, backward, window, distance)


def choose_pair(seats: list[SeatSpot]) -> SeatPair | None:
    """Choose the best pair inside one carriage.

    Seats are read in row and index order. The first side-by-side pair
    whose person-1 seat faces nobody is returned at once. Every weaker
    pair is kept only until a better rank appears.

    Args:
        seats: Free seats in one carriage. Occupied seats stay out of the
            list, but their indexes still mark the gaps they leave.

    Returns:
        The chosen pair, or None when the carriage has fewer than two
        free seats.
    """
    ordered = sorted(seats, key=lambda spot: (spot.row, spot.index))
    best: SeatPair | None = None
    for left_index, left in enumerate(ordered):
        for right in ordered[left_index + 1:]:
            first, second = _person_one(left, right)
            rank = _pair_rank(first, second)
            if rank[0] == 0:
                return SeatPair(rank, first, second, "")
            if best is None or rank < best.rank:
                best = SeatPair(rank, first, second, "")
    return best


def _free_spots(page: Page, forward_is_inverted: bool) -> list[SeatSpot]:
    """Read the free seats of the open carriage.

    Args:
        page: Purchase page showing one carriage.
        forward_is_inverted: Whether forward seats use the inverted class
            in this carriage.

    Returns:
        Free enabled seats, without wheelchair or bicycle places. The
        index counts every seat along the row, including occupied ones.
    """
    rows = page.locator(".scroll-container > .scroll-row")
    count = rows.count()
    windows = {0, count - 1} if count else set()
    spots: list[SeatSpot] = []
    for row_index in range(count):
        seats = rows.nth(row_index).locator("button.seat:not(.seat--space):not(.clean-seat)")
        for seat_index in range(seats.count()):
            seat = seats.nth(seat_index)
            classes = seat.get_attribute("class") or ""
            if "seat--free" not in classes or seat.get_attribute("disabled") is not None:
                continue
            if seat.locator(".accessibility-wheelchair, .accessibility-bicycle").count() > 0:
                continue
            number = _seat_number(seat)
            if not number:
                continue
            spots.append(
                SeatSpot(
                    row=row_index,
                    index=seat_index,
                    number=number,
                    by_window=row_index in windows,
                    faces_other=_faces_other(seat),
                    faces_forward=_faces_forward(seat, forward_is_inverted),
                    has_socket=seat.locator(".accessibility-power").count() > 0,
                )
            )
    return spots


def find_seat_pair(page: Page) -> SeatPair | None:
    """Find the best free pair on the open seat map.

    Carriages marked 100% full are skipped. The first side-by-side pair
    whose person-1 seat faces nobody ends the scan. Otherwise the best
    pair seen so far is kept until every other carriage is read.

    Args:
        page: Purchase page showing the carriage list and the seat map.
            Free seats must already be visible.

    Returns:
        The pair and its carriage, or None when no carriage has two free
        seats. The caller then picks two separate seats.
    """
    page.locator(
        ".seating-map__attribute-direction img[alt='arrow-direction']"
    ).first.wait_for(timeout=20_000)
    best: SeatPair | None = None
    carriages = page.get_by_role("listbox").get_by_role("option", disabled=False)
    for index in range(carriages.count()):
        carriage = carriages.nth(index)
        label = carriage.get_attribute("aria-label") or ""
        if "100%" in label:
            continue
        _open_carriage(page, carriage)
        found = choose_pair(_free_spots(page, _forward_is_inverted(page)))
        if found is None:
            continue
        found = found._replace(carriage=_carriage_label(carriage))
        if found.rank[0] == 0:
            return found
        if best is None or found.rank < best.rank:
            best = found
    return best


def _single_rank(spot: SeatSpot) -> tuple[int, int, int]:
    """Rank one seat with the weekly booking's rank.

    Args:
        spot: A free seat already read from the map.

    Returns:
        The rank from the single-passenger booking. A smaller tuple is better.
    """
    if spot.has_socket:
        place = "socket"
    elif spot.by_window:
        place = "window"
    else:
        place = "aisle"
    return _rank(place, spot.faces_forward, spot.faces_other)


def _best_single(page: Page) -> tuple[str, str] | None:
    """Return the best free seat when no carriage has a pair.

    Carriages marked 100% full are skipped. The rank matches the weekly
    single-seat order.

    Args:
        page: Seat map in edit mode.

    Returns:
        The carriage label and the seat number. None when no free seat
        remains.
    """
    best_rank: tuple[int, int, int] | None = None
    best: tuple[str, str] | None = None
    carriages = page.get_by_role("listbox").get_by_role("option", disabled=False)
    for index in range(carriages.count()):
        carriage = carriages.nth(index)
        label = carriage.get_attribute("aria-label") or ""
        if "100%" in label:
            continue
        _open_carriage(page, carriage)
        name = _carriage_label(carriage)
        for spot in _free_spots(page, _forward_is_inverted(page)):
            rank = _single_rank(spot)
            if best_rank is None or rank < best_rank:
                best_rank = rank
                best = (name, spot.number)
    return best


def _alone_pair(carriage: str, number: str) -> SeatPair:
    """Return a pair that records only person 1's seat.

    Args:
        carriage: Carriage label of the seat just kept.
        number: Printed seat number.

    Returns:
        A pair whose second number is empty. Person 2 has no saved neighbor.
    """
    empty = SeatSpot(0, 0, "", False, False, False, False)
    kept = SeatSpot(0, 0, number, False, False, False, False)
    return SeatPair((9, 0, 0, 0, 0), kept, empty, carriage)


def _open_editor(page: Page) -> None:
    """Open the seat editor without leaving the carriage map.

    Args:
        page: Purchase page showing the assigned seat.
    """
    page.locator(
        ".seating-map__attribute-direction img[alt='arrow-direction']"
    ).first.wait_for(timeout=20_000)
    page.locator("button.seat.seat--active:not(.clean-seat)").first.wait_for(timeout=20_000)
    page.get_by_role("button", name="Alterar lugares").click()
    page.get_by_role("button", name="Guardar novos lugares").wait_for(timeout=15_000)


def _save_open_seat(page: Page, carriage: str, number: str) -> bool:
    """Save a free seat that is already on the open editor.

    Guardar is pressed. Avançar para pagamento and Confirmar are not.

    Args:
        page: Seat map in edit mode.
        carriage: Carriage label before the first comma.
        number: Printed seat number to select.

    Returns:
        True when the seat was saved. False when the carriage is not in
        the current list or the seat is not free.
    """
    if not _open_named_carriage(page, carriage):
        print(f"Вагон {carriage} не найден в текущем списке. Сохранение не нажато.\n")
        return False
    seat = _free_seat(page, number)
    if seat is None:
        print(f"Место {number} не свободно. Сохранение не нажато.\n")
        return False
    _save_seat(page, seat, _seat_choice(page, seat, _forward_is_inverted(page)))
    return True


def _reach_seat_map(
    page: Page,
    account: Account,
    start_date: str,
    departure_station: str,
    arrival_station: str,
    departure: str,
) -> bool:
    """Sign in and stop on the seat map, before any seat is saved.

    Args:
        page: Empty browser page.
        account: Passenger whose login and rail pass are used.
        start_date: Travel date as YYYY-MM-DD.
        departure_station: CP id of the origin station.
        arrival_station: CP id of the destination station.
        departure: Departure time as HH:MM.

    Returns:
        True when the seat map is open. False when the train is missing
        or CP shows the no-seat page.
    """
    opened = open_seat_map(
        page, account, start_date, departure_station, arrival_station, departure
    )
    if opened == "missing":
        print("Поезда нет в списке. Confirmar не нажимался.\n")
        return False
    if opened == "no-seats":
        print("CP не открыл места. Confirmar не нажимался.\n")
        return False
    return True


def preview_two(
    first: Account,
    second: Account,
    start_date: str,
    departure_station: str,
    arrival_station: str,
    departure: str,
) -> None:
    """Show both passengers choosing seats, without buying.

    Two windows stay open. Person 1 saves one seat of the chosen pair.
    Person 2 then saves the other seat. Payment is not opened. Confirmar
    is not pressed. Enter closes both windows.

    Args:
        first: Person 1's login, password, and rail-pass card.
        second: Person 2's login, password, and rail-pass card.
        start_date: Travel date as YYYY-MM-DD.
        departure_station: CP id of the origin station.
        arrival_station: CP id of the destination station.
        departure: Departure time as HH:MM.
    """
    with sync_playwright() as playwright:
        first_browser = playwright.chromium.launch(headless=False, slow_mo=400)
        second_browser = playwright.chromium.launch(headless=False, slow_mo=400)
        first_page = first_browser.new_context(locale="pt-PT").new_page()
        second_page = second_browser.new_context(locale="pt-PT").new_page()
        try:
            if not _reach_seat_map(
                first_page, first, start_date, departure_station, arrival_station, departure
            ):
                return
            _open_editor(first_page)
            pair = find_seat_pair(first_page)
            if pair is None:
                print("Пары в одном вагоне нет. Confirmar не нажимался.\n")
                return
            print(
                f"Пара: {pair.first.number} и {pair.second.number}, {pair.carriage}. "
                "Сохраняем место пассажира 1.\n"
            )
            if not _save_open_seat(first_page, pair.carriage, pair.first.number):
                return
            if not _reach_seat_map(
                second_page, second, start_date, departure_station, arrival_station, departure
            ):
                return
            _open_editor(second_page)
            print(f"Сохраняем место пассажира 2: {pair.second.number}.\n")
            _save_open_seat(second_page, pair.carriage, pair.second.number)
        except (Exception, SystemExit):
            traceback.print_exc()
        finally:
            print("Оплата не открывалась. Confirmar не нажимался. Enter закроет оба окна.\n")
            try:
                input()
            except EOFError:
                pass
            first_browser.close()
            second_browser.close()


def _pay(page: Page) -> str:
    """Open payment and press Confirmar.

    Args:
        page: Page where the seat has already been saved.

    Returns:
        purchased when the success page is visible. unconfirmed when
        Confirmar was pressed and that page did not open.
    """
    _advance(page)
    status, _url = complete_payment(page)
    if status == "purchased":
        return "purchased"
    return "unconfirmed"


def buy_passenger(
    account: Account,
    start_date: str,
    departure_station: str,
    arrival_station: str,
    departure: str,
    carriage: str = "",
    number: str = "",
    alone: bool = False,
) -> tuple[str, SeatPair | None]:
    """Buy one passenger in a hidden browser.

    An empty carriage and number mean person 1: a pair is chosen and the
    first seat is bought. When every carriage is 100% full, the assigned
    seat is bought at once and no other seat is compared. When no carriage
    has two free seats, person 1 buys the best remaining seat and person 2
    is left without a saved number. A saved carriage and number mean
    person 2's remembered seat. alone means person 2 searches for any
    free seat.

    Args:
        account: This passenger's login, password, and rail-pass card.
        start_date: Travel date as YYYY-MM-DD.
        departure_station: CP id of the origin station.
        arrival_station: CP id of the destination station.
        departure: Departure time as HH:MM.
        carriage: Carriage label saved after person 1. Empty for person 1.
        number: Seat number to buy. Empty when this passenger still chooses.
        alone: Search for the best free seat and do not look for a pair.
            Used when person 2 has no saved neighbor.

    Returns:
        The purchase status and, for person 1, the chosen pair. The
        pair's second number is empty when person 1 sat alone. Person 2
        returns None for the pair. no-seats means CP showed sem-lugares.
        failed means the train was missing or no free seat could be saved.
        None for the pair also means no seat was saved.
    """
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_context(locale="pt-PT").new_page()
        try:
            opened = open_seat_map(
                page, account, start_date, departure_station, arrival_station, departure
            )
            if opened == "no-seats":
                print("CP не открыл места. Confirmar не нажимался.\n")
                return "no-seats", None
            if opened != "ready":
                print("Поезда нет в списке. Confirmar не нажимался.\n")
                return "failed", None
            assigned = confirm_assigned_seat(page)
            if assigned is not None:
                carriage, number = assigned
                status, _url = complete_payment(page)
                if status != "purchased":
                    status = "unconfirmed"
                if alone:
                    return status, None
                return status, _alone_pair(carriage, number)
            _open_editor(page)
            pair: SeatPair | None = None
            if not number and not alone:
                pair = find_seat_pair(page)
                if pair is not None:
                    print(
                        f"Пара: {pair.first.number} и {pair.second.number}, {pair.carriage}. "
                        "Покупаем место пассажира 1.\n"
                    )
                    carriage = pair.carriage
                    number = pair.first.number
            if not number:
                single = _best_single(page)
                if single is None:
                    print("Свободных мест нет. Confirmar не нажимался.\n")
                    return "failed", None
                carriage, number = single
                if alone:
                    print(f"Ищем место пассажира 2. Покупаем {number}, {carriage}.\n")
                else:
                    print(
                        "Пары в одном вагоне нет. "
                        f"Покупаем место пассажира 1: {number}, {carriage}.\n"
                    )
            elif pair is None:
                print(f"Покупаем место пассажира 2: {number}, {carriage}.\n")
            if not _save_open_seat(page, carriage, number):
                return "failed", None
            status = _pay(page)
            if pair is None and not alone:
                pair = _alone_pair(carriage, number)
            return status, None if alone else pair
        finally:
            browser.close()
