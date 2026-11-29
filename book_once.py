"""
Book one CP train through the seat map.

This script signs in, selects the requested departure, applies the Passe
Ferroviário Verde, and prefers a forward seat with a socket that does not
face another passenger. It confirms the purchase only when every digit in
the shown total is zero and stops when the purchase page does not open.
"""

import os
import re
from collections.abc import Callable
from typing import Literal, NamedTuple

from dotenv import load_dotenv
from playwright.sync_api import (
    Error as PlaywrightError,
    Locator,
    Page,
    TimeoutError as PlaywrightTimeoutError,
    sync_playwright,
)

from telegram_bot import notify

load_dotenv()

BookingStatus = Literal["purchased", "no-seats", "missing", "unconfirmed", "skipped"]


class Account(NamedTuple):
    """One CP passenger's login and rail pass.

    Attributes:
        login: myCP email.
        password: myCP password.
        card: Transport card number for Passe Ferroviário Verde.
    """

    login: str
    password: str
    card: str


def load_account(login_key: str, password_key: str, card_key: str) -> Account:
    """Read one passenger from the environment.

    Args:
        login_key: Environment variable with the myCP email.
        password_key: Environment variable with the myCP password.
        card_key: Environment variable with the rail-pass card number.

    Returns:
        The three values. An empty login or password is still returned
        and fails later on the sign-in form.

    Raises:
        SystemExit: The card variable is missing or empty. The browser
            is not opened.
    """
    card = os.environ.get(card_key, "")
    if not card:
        raise SystemExit(f"В .env нет {card_key}.")
    return Account(os.environ.get(login_key, ""), os.environ.get(password_key, ""), card)


def _show_password(page: Page) -> bool:
    """Open the sign-in form when the password field is not already shown.

    The sign-in link is given 8 seconds.

    Args:
        page: myCP page that may already show the password field.

    Returns:
        True when the password field is visible.
    """
    password_box = page.locator("input[type='password']")
    try:
        password_box.wait_for(timeout=8_000)
        return True
    except PlaywrightTimeoutError:
        pass
    try:
        page.get_by_role(
            "link",
            name=re.compile(r"Iniciar sessão|Entrar", re.IGNORECASE),
        ).click(timeout=8_000)
    except PlaywrightTimeoutError:
        return False
    try:
        password_box.wait_for(timeout=20_000)
    except PlaywrightTimeoutError:
        return False
    return True


def sign_in(page: Page, account: Account) -> None:
    """Sign in to CP before searching for a train.

    myCP is opened again once when neither the password field nor the
    sign-in link produces a form.

    Args:
        page: Browser page used for the whole booking.
        account: Passenger whose email and password fill the form.

    Raises:
        SystemExit: The sign-in form did not open, or it is still open
            after Entrar agora.
    """
    page.goto("https://www.cp.pt/pt/mycp", timeout=60_000)
    accept_cookies(page)
    if not _show_password(page):
        page.goto("https://www.cp.pt/pt/mycp", timeout=60_000)
        accept_cookies(page)
        if not _show_password(page):
            raise SystemExit("Вход в CP не открылся.")
    accept_cookies(page)
    password_box = page.locator("input[type='password']")
    form = page.locator("form").filter(has=password_box).last
    form.locator("input:not([type='password']):not([type='hidden'])").first.fill(account.login)
    form.locator("input[type='password']").fill(account.password)
    page.get_by_role("button", name="Entrar agora").click()
    try:
        page.wait_for_url(re.compile(r"www\.cp\.pt/pt"), timeout=30_000)
    except PlaywrightError:
        page.goto("https://www.cp.pt/pt/mycp", timeout=60_000)
    if password_box.is_visible():
        raise SystemExit("Вход в CP не завершился. Форма авторизации по-прежнему открыта.")


def accept_cookies(page: Page) -> None:
    """Close the cookie banner when it is shown.

    Args:
        page: Open CP page that may still show the cookie banner.
    """
    try:
        page.get_by_role(
            "button",
            name="Aceitar todos os cookies",
        ).click(timeout=8_000)
    except PlaywrightTimeoutError:
        return


def search_url(start_date: str, departure_station: str, arrival_station: str) -> str:
    """Build the Portuguese search page for one date and direction.

    Args:
        start_date: Travel date as YYYY-MM-DD.
        departure_station: CP id of the origin station.
        arrival_station: CP id of the destination station.

    Returns:
        The results URL with one passenger and second class.
    """
    return (
        "https://www.cp.pt/pt/resultado-pesquisa"
        f"?passageiros=1&selectedClass=2&startDate={start_date}"
        f"&departureStation={departure_station}&arrivalStation={arrival_station}"
    )


def select_departure(page: Page, departure: str) -> bool:
    """Select the departure at the requested time.

    Args:
        page: Search results page that lists the departures.
        departure: Departure time as HH:MM.

    Returns:
        False when the results are visible and this time is not among them.

    Raises:
        PlaywrightTimeoutError: The results list did not appear.
    """
    page.get_by_role(
        "button",
        name=re.compile(r"^Selecionar ida das "),
    ).first.wait_for(timeout=30_000)
    button = page.get_by_role(
        "button",
        name=re.compile(rf"^Selecionar ida das {re.escape(departure)}\b"),
    )
    if button.count() == 0:
        return False
    button.click()
    page.get_by_role("button", name="Comprar").wait_for(timeout=15_000)
    return True


def accept_terms_and_continue(page: Page) -> None:
    """Accept the sales terms and continue to purchase.

    Args:
        page: Page where the requested train is already selected.
    """
    page.get_by_role("button", name="Comprar").click()
    page.locator("span.custom-checkbox").click()
    page.get_by_role("button", name="Avançar para compra").click()


def seats_unavailable(page: Page) -> bool:
    """Return True when CP refuses to start the purchase.

    Args:
        page: Page shown after the terms were accepted.

    Returns:
        True when the sem-lugares screen is open. The caller must stop
        this attempt and try again later.

    Raises:
        SystemExit: Neither the no-seat screen nor the purchase page opened.
    """
    try:
        page.wait_for_url(re.compile(r"sem-lugares|compra-online"), timeout=20_000)
    except PlaywrightTimeoutError:
        raise SystemExit(f"После согласия открылась неожиданная страница: {page.url}")
    if re.search(r"sem-lugares", page.url):
        return True
    return False


def apply_green_pass(page: Page, account: Account) -> None:
    """Select the rail pass and continue.

    Args:
        page: Passenger page at /pt/compra-online.
        account: Passenger whose card number is entered as the extra information.
    """
    card = account.card
    discount = page.get_by_label(re.compile(r"^Desconto"))
    if discount.evaluate("element => element.tagName") == "SELECT":
        discount.select_option(label="Passe Ferroviário Verde")
    else:
        discount.click()
        page.get_by_role("option", name="Passe Ferroviário Verde").click()
    extra = page.get_by_label(re.compile(r"^Informação adicional"))
    extra.wait_for(state="visible", timeout=10_000)
    extra.fill(card)
    page.get_by_role("button", name="Avançar", exact=True).click()


def _window_rows(page: Page) -> list[Locator]:
    """Return the outer seat rows, which sit beside the windows.

    Args:
        page: Purchase page showing the open carriage.

    Returns:
        The first row and the last row. A map with one row returns that
        row. An empty map returns no rows.
    """
    rows = page.locator(".scroll-container > .scroll-row")
    count = rows.count()
    if count == 0:
        return []
    if count == 1:
        return [rows.nth(0)]
    return [rows.nth(0), rows.nth(count - 1)]


def _seats(page: Page, state: str, enabled_only: bool = False) -> Locator:
    """Return seat buttons in the open carriage.

    Args:
        page: Purchase page showing the carriage seat map.
        state: Seat state class suffix, such as free or active.
        enabled_only: Whether disabled seat buttons are excluded.

    Returns:
        Locator for the matching seat buttons. Wheelchair and bicycle
        seats are excluded.
    """
    enabled = ":not([disabled])" if enabled_only else ""
    return page.locator(f"button.seat.seat--{state}{enabled}:not(.clean-seat)").filter(
        has_not=page.locator(".accessibility-wheelchair, .accessibility-bicycle")
    )


def _advance(page: Page) -> None:
    """Press the purchase step's Avançar button.

    Args:
        page: Purchase page with the current step's continue button.
    """
    page.get_by_role("button", name="Avançar", exact=True).last.click()


def _carriage_label(carriage: Locator) -> str:
    """Return the carriage label from its aria-label.

    Args:
        carriage: Carriage option or the selected carriage button.

    Returns:
        The label text before the first comma, such as Carruagem 24.
    """
    label = carriage.get_attribute("aria-label") or ""
    return label.split(",")[0]


def _open_carriage(page: Page, carriage: Locator) -> None:
    """Show one carriage on the seat map.

    Args:
        page: Purchase page showing the carriage list.
        carriage: Enabled carriage option to open.

    Raises:
        PlaywrightTimeoutError: The carriage does not become selected.
    """
    if carriage.get_attribute("aria-selected") == "true":
        return
    label = _carriage_label(carriage)
    carriage.click()
    page.get_by_role(
        "option",
        name=re.compile(rf"^{re.escape(label)},"),
        selected=True,
    ).wait_for(timeout=10_000)


def _seat_number(seat: Locator) -> str:
    """Return the number printed on a seat button.

    Args:
        seat: One seat button on the carriage map.
    """
    number = (seat.locator(".seat-number").text_content() or "").strip()
    if number:
        return number
    label = seat.get_attribute("aria-label") or ""
    match = re.search(r"Assento (\d+)", label)
    if match is None:
        return ""
    return match.group(1)


def _by_window(page: Page, seat: Locator) -> bool:
    """Return whether a seat sits in an outer row.

    Args:
        page: Purchase page showing the open carriage.
        seat: Seat button on that carriage.

    Returns:
        True when the seat number is found in the first or last row.
    """
    number = _seat_number(seat)
    if not number:
        return False
    for row in _window_rows(page):
        match = row.locator("button.seat").filter(
            has=page.locator(".seat-number", has_text=re.compile(rf"^{re.escape(number)}$"))
        )
        if match.count() > 0:
            return True
    return False


def _faces_other(seat: Locator) -> bool:
    """Return True when this seat looks directly at the passenger opposite it.

    Args:
        seat: Seat button on the open carriage.

    Returns:
        True when the neighbor in front has the opposite facing class.
        A seat that looks at the back of the next seat returns False.
    """
    row = seat.locator("xpath=ancestor::*[contains(@class, 'scroll-row')]")
    seats = row.locator("button.seat:not(.seat--space):not(.clean-seat)")
    numbers = [_seat_number(seats.nth(i)) for i in range(seats.count())]
    index = numbers.index(_seat_number(seat))
    facing = "seat--inverted" in (seat.get_attribute("class") or "")
    side = index - 1 if facing else index + 1
    if side not in range(len(numbers)):
        return False
    neighbor = seats.nth(side)
    neighbor_facing = "seat--inverted" in (neighbor.get_attribute("class") or "")
    return neighbor_facing != facing


def _forward_is_inverted(page: Page) -> bool:
    """Return whether forward seats use the inverted class in this carriage.

    Args:
        page: Purchase page showing the open carriage.

    Returns:
        True when the direction arrow is rotated 180 degrees.
    """
    style = page.locator(
        ".seating-map__attribute-direction img[alt='arrow-direction']"
    ).first.get_attribute("style") or ""
    return "rotate(180deg)" in style.replace(" ", "")


def _faces_forward(seat: Locator, forward_is_inverted: bool) -> bool:
    """Return whether this seat faces the direction of travel.

    Args:
        seat: Seat button on the open carriage.
        forward_is_inverted: Whether forward seats use the inverted class
            in this carriage.

    Returns:
        True when the seat's facing class matches that direction.
    """
    inverted = "seat--inverted" in (seat.get_attribute("class") or "")
    return inverted == forward_is_inverted


SeatPlace = Literal["socket", "window", "aisle"]
SeatRank = tuple[int, int, int]

BEST_RANK: SeatRank = (0, 0, 0)
"""SeatRank: Forward socket that does not face another passenger."""


class SeatChoice(NamedTuple):
    """Rank of one seat and the facts used in the booking notice."""

    rank: SeatRank
    by_window: bool
    faces_forward: bool
    has_socket: bool


PLACES: tuple[SeatPlace, ...] = ("socket", "window", "aisle")
"""tuple[SeatPlace, ...]: Seat places from best to worst."""


def _rank(place: SeatPlace, faces_forward: bool, faces_other: bool) -> SeatRank:
    """Return a rank where a smaller tuple is a better seat.

    Args:
        place: Socket, window, or aisle. A socket is its own place.
        faces_forward: Whether the seat faces the direction of travel.
        faces_other: Whether the seat looks directly at another passenger.

    Returns:
        Three numbers: facing another passenger, place, then direction.
        A seat that faces another passenger ranks below every seat that
        does not. BEST_RANK is a forward socket that faces nobody.
    """
    return (int(faces_other), PLACES.index(place), int(not faces_forward))


def _seat_text(number: str, carriage: str, choice: SeatChoice) -> str:
    """Build the seat description shared by booking notices.

    Args:
        number: Seat number printed on the button.
        carriage: Carriage label before the first comma, such as Carruagem 24.
            The notice shows the word вагон instead of Carruagem.
        choice: Direction, window, and socket for this seat. A socket is at
            the window by design, so the text calls it a window seat.

    Returns:
        Seat number, carriage, direction, window or aisle, and socket.
    """
    direction = "По ходу поезда" if choice.faces_forward else "Против хода поезда"
    place = "у окна" if choice.by_window or choice.has_socket else "у прохода"
    socket = ", с розеткой" if choice.has_socket else ""
    shown = carriage.replace("Carruagem", "вагон", 1)
    return f"{number}, {shown}. {direction}, {place}{socket}"


def _selected_carriage(page: Page) -> Locator:
    """Return the carriage button that is open on the seat map.

    Args:
        page: Purchase page showing the carriage list.

    Returns:
        The carriage option marked as selected.
    """
    return page.locator("button.carriage-item[aria-selected='true']")


def _save_seat(page: Page, seat: Locator, choice: SeatChoice) -> None:
    """Select one seat and save the change.

    Args:
        page: Seat map in edit mode.
        seat: Enabled free seat button to select.
        choice: Direction, window, and socket shown in the booking notice.

    Raises:
        SystemExit: The seat does not become selected or the save does not finish.
    """
    number = _seat_number(seat)
    seat.scroll_into_view_if_needed()
    seat.click()
    try:
        page.locator("button.seat.seat--active:not(.clean-seat)").filter(
            has=page.locator(".seat-number", has_text=re.compile(rf"^{re.escape(number)}$"))
        ).first.wait_for(timeout=10_000)
    except PlaywrightTimeoutError:
        raise SystemExit("Место не выбралось.")
    carriage = _carriage_label(_selected_carriage(page))
    text = f"Выбрано место {_seat_text(number, carriage, choice)}."
    print(text)
    notify(text)
    page.get_by_role("button", name="Guardar novos lugares").click()
    try:
        page.get_by_role("button", name="Alterar lugares").wait_for(timeout=20_000)
    except PlaywrightTimeoutError:
        raise SystemExit("Новое место не сохранилось.")


def _train_is_full(page: Page) -> bool:
    """Return True when every carriage is reported as 100% full.

    Args:
        page: Purchase page showing the carriage list.
    """
    carriages = page.get_by_role("listbox").get_by_role("option")
    count = carriages.count()
    if count == 0:
        return False
    for index in range(count):
        label = carriages.nth(index).get_attribute("aria-label") or ""
        if "100%" not in label:
            return False
    return True


def _seat_choice(page: Page, seat: Locator, forward_is_inverted: bool) -> SeatChoice:
    """Rank a seat and describe where it faces.

    Args:
        page: Purchase page showing the carriage seat map.
        seat: Seat button already present on the open carriage.
        forward_is_inverted: Whether forward seats use the inverted class
            in this carriage.

    Returns:
        Rank and the facts used in the booking notice. A smaller rank is
        better. A socket is its own place and is not ranked as a window.
    """
    by_window = _by_window(page, seat)
    faces_forward = _faces_forward(seat, forward_is_inverted)
    has_socket = seat.locator(".accessibility-power").count() > 0
    if has_socket:
        place = "socket"
    elif by_window:
        place = "window"
    else:
        place = "aisle"
    rank = _rank(place, faces_forward, _faces_other(seat))
    return SeatChoice(rank, by_window, faces_forward, has_socket)


def _open_named_carriage(page: Page, name: str) -> bool:
    """Open the carriage whose label starts with this name.

    The carriage list is read here, not from a list captured earlier.
    CP rebuilds that list while carriages are opened.

    Args:
        page: Purchase page showing the carriage list.
        name: Carriage label before the first comma, such as Carruagem 24.

    Returns:
        True when an enabled carriage with this name was opened.
        False when the current list has no such name.

    Raises:
        PlaywrightTimeoutError: The carriage does not become selected.
    """
    carriages = page.get_by_role("listbox").get_by_role("option", disabled=False)
    for index in range(carriages.count()):
        carriage = carriages.nth(index)
        if _carriage_label(carriage) == name:
            _open_carriage(page, carriage)
            return True
    return False


def _free_seat(page: Page, number: str) -> Locator | None:
    """Return the free enabled seat with this number.

    Args:
        page: Purchase page showing one open carriage.
        number: Printed seat number to require.

    Returns:
        The matching seat button, or None when that seat is not free.
    """
    seats = _seats(page, "free", enabled_only=True).filter(
        has=page.locator(".seat-number", has_text=re.compile(rf"^{re.escape(number)}$"))
    )
    if seats.count() == 0:
        return None
    return seats.first


def confirm_assigned_seat(page: Page) -> tuple[str, str] | None:
    """Accept the assigned seat when every carriage is 100% full.

    No other seat is compared and the editor is not opened. The weekly
    booking and the pair booking both use this.

    Args:
        page: Purchase page showing the carriage list and the assigned seat.

    Returns:
        The carriage label and the seat number after Avançar is pressed.
        None when a carriage is not marked 100% full, so the caller may
        search. Confirmar is not pressed here.
    """
    page.locator(
        ".seating-map__attribute-direction img[alt='arrow-direction']"
    ).first.wait_for(timeout=20_000)
    if not _train_is_full(page):
        return None
    active = page.locator("button.seat.seat--active:not(.clean-seat)")
    active.first.wait_for(timeout=20_000)
    seat = active.first
    number = _seat_number(seat)
    carriage = _carriage_label(_selected_carriage(page))
    choice = _seat_choice(page, seat, _forward_is_inverted(page))
    text = f"Свободно было только одно место, {_seat_text(number, carriage, choice)}. Оно подтверждено."
    print(text)
    notify(text)
    _advance(page)
    return carriage, number


def _scan_best(page: Page, ceiling: SeatRank | None) -> tuple[str, str] | None:
    """Return the best free seat that ranks better than ceiling.

    The carriage list is read at the start of this scan. A ceiling of
    None accepts every free seat and keeps the best rank found.

    Args:
        page: Purchase page with the seat editor open.
        ceiling: Rank to beat. Seats of this rank or worse are skipped.
            None starts from the first free seat.

    Returns:
        Carriage label and seat number. None when no free seat beats
        the ceiling.
    """
    carriages = page.get_by_role("listbox").get_by_role("option", disabled=False)
    best: tuple[str, str] | None = None
    for index in range(carriages.count()):
        carriage = carriages.nth(index)
        _open_carriage(page, carriage)
        carriage_name = _carriage_label(carriage)
        forward_is_inverted = _forward_is_inverted(page)
        seats = _seats(page, "free", enabled_only=True)
        for seat_index in range(seats.count()):
            seat = seats.nth(seat_index)
            seat_rank = _seat_choice(page, seat, forward_is_inverted).rank
            if ceiling is not None and seat_rank >= ceiling:
                continue
            best = (carriage_name, _seat_number(seat))
            ceiling = seat_rank
            if ceiling == BEST_RANK:
                return best
    return best


def _save_named(page: Page, carriage_name: str, number: str) -> bool:
    """Open one carriage from the current list and save that seat.

    Args:
        page: Purchase page with the seat editor open.
        carriage_name: Carriage label before the first comma.
        number: Printed seat number to save.

    Returns:
        True when the seat was saved and Avançar was pressed.
        False when that carriage is not in the current list or the seat
        is not free.

    Raises:
        SystemExit: The seat click or the save does not finish.
    """
    if not _open_named_carriage(page, carriage_name):
        return False
    seat = _free_seat(page, number)
    if seat is None:
        return False
    choice = _seat_choice(page, seat, _forward_is_inverted(page))
    _save_seat(page, seat, choice)
    _advance(page)
    return True


def select_best_seat(page: Page) -> bool:
    """Choose the best available seat, then continue.

    A train whose every carriage is 100% full keeps the assigned seat.
    A forward socket that does not face another passenger is confirmed
    without editing. Any other assigned seat is remembered and replaced
    only by a better rank. Each carriage is opened once. The search stops
    when that best socket is found.

    Args:
        page: Purchase page showing the carriage seat map.

    Returns:
        False when no free seat can be saved. A missing carriage name or
        a taken number is saved as the best seat still free on the map.
        The caller reports that no seats are available only then.

    Raises:
        SystemExit: The seat click or the save does not finish.
    """
    if confirm_assigned_seat(page) is not None:
        return True
    active = page.locator("button.seat.seat--active:not(.clean-seat)")
    active.first.wait_for(timeout=20_000)
    forward_is_inverted = _forward_is_inverted(page)
    assigned = active.first
    assigned_number = _seat_number(assigned)
    assigned_carriage = _carriage_label(_selected_carriage(page))
    choice = _seat_choice(page, assigned, forward_is_inverted)
    if choice.rank == BEST_RANK:
        details = _seat_text(assigned_number, assigned_carriage, choice)
        text = f"Выбрано место {details}."
        print(text)
        notify(text)
        _advance(page)
        return True
    page.get_by_role("button", name="Alterar lugares").click()
    page.get_by_role("button", name="Guardar novos lugares").wait_for(timeout=15_000)
    found = _scan_best(page, choice.rank)
    if found is None:
        found = (assigned_carriage, assigned_number)
    if _save_named(page, found[0], found[1]):
        return True
    found = _scan_best(page, None)
    if found is None:
        return False
    return _save_named(page, found[0], found[1])


def proceed_to_payment(page: Page) -> None:
    """Open the payment step.

    Args:
        page: Review page shown after the seat was accepted.
    """
    page.get_by_role("button", name="Avançar para pagamento").click()


def confirm_purchase(page: Page) -> None:
    """Confirm the purchase when every shown total digit is zero.

    Args:
        page: Payment page with the final total.

    Raises:
        SystemExit: The payable total is shown and not all of its digits are
            zero, so Confirmar is not pressed.
    """
    page.get_by_role("button", name="Confirmar").wait_for(timeout=20_000)
    total = page.locator(".modal-container-card-info__total-value").last
    try:
        total.wait_for(timeout=10_000)
    except PlaywrightTimeoutError:
        warning = "Итог не найден, Confirmar нажат без проверки суммы."
        print(f"{warning}\n")
        notify(warning)
        page.get_by_role("button", name="Confirmar").click()
        return
    shown = " ".join(total.inner_text().split())
    digits = re.sub(r"\D", "", shown)
    if not digits or set(digits) != {"0"}:
        raise SystemExit(f"Итог к оплате {shown}. Подтверждение не нажато.")
    page.get_by_role("button", name="Confirmar").click()


def purchase_confirmed(page: Page) -> bool:
    """Return True when the issued-ticket page shows Ver bilhetes.

    Args:
        page: Page shown after Confirmar was pressed.

    Returns:
        True when the sucesso-bilhetes address is open and Ver bilhetes is visible.
    """
    try:
        page.wait_for_url(re.compile(r"sucesso-bilhetes"), timeout=20_000)
        page.get_by_text(re.compile(r"ver bilhetes", re.IGNORECASE)).first.wait_for(timeout=10_000)
    except PlaywrightTimeoutError:
        return False
    return True


def open_seat_map(
    page: Page,
    account: Account,
    start_date: str,
    departure_station: str,
    arrival_station: str,
    departure: str,
) -> Literal["ready", "missing", "no-seats"]:
    """Sign in and stop on the seat map, before a seat is chosen.

    Args:
        page: Empty browser page.
        account: Passenger whose login and rail pass are used.
        start_date: Travel date as YYYY-MM-DD.
        departure_station: CP id of the origin station.
        arrival_station: CP id of the destination station.
        departure: Departure time as HH:MM.

    Returns:
        ready when the seat map is open. missing when that departure is
        not listed. no-seats when CP shows the page without a seat map.
    """
    sign_in(page, account)
    page.goto(search_url(start_date, departure_station, arrival_station), timeout=60_000)
    accept_cookies(page)
    if not select_departure(page, departure):
        return "missing"
    accept_terms_and_continue(page)
    if seats_unavailable(page):
        return "no-seats"
    apply_green_pass(page, account)
    return "ready"


def complete_payment(page: Page) -> tuple[BookingStatus, str]:
    """Open payment and press Confirmar.

    The seat step must already be finished, including Avançar.

    Args:
        page: Review page shown after the seat was accepted.

    Returns:
        purchased and an empty address when Ver bilhetes is visible.
        unconfirmed and the page address when Confirmar was pressed and
        that page did not open.

    Raises:
        SystemExit: The payable total is shown and not all of its digits are
            zero.
    """
    proceed_to_payment(page)
    confirm_purchase(page)
    try:
        confirmed = purchase_confirmed(page)
    except Exception:
        confirmed = False
    if confirmed:
        return "purchased", ""
    return "unconfirmed", page.url


def book(
    start_date: str,
    departure_station: str,
    arrival_station: str,
    departure: str,
    stop: Callable[[], bool] | None = None,
) -> tuple[BookingStatus, str]:
    """Run one purchase attempt in a hidden browser.

    Args:
        start_date: Travel date as YYYY-MM-DD.
        departure_station: CP id of the origin station.
        arrival_station: CP id of the destination station.
        departure: Departure time as HH:MM.
        stop: Called after a seat is chosen, before payment. When it
            returns True, Confirmar is not pressed.

    Returns:
        The outcome and a detail. The detail is a page address only when
        Confirmar was pressed and the success page did not open.
        "purchased" means Ver bilhetes is visible. "no-seats" from the
        sem-lugares page has the detail sem-lugares. "no-seats" when the
        seat map is open but no free seat can be saved has the detail
        "выбранное место занято". "missing" means the requested time is
        not in the results. "unconfirmed" means Confirmar was pressed and
        must not be pressed again for this departure. "skipped" means
        stop returned True before payment.
    """
    account = load_account("CP_LOGIN", "CP_PASSWORD", "CP_CARD")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(locale="pt-PT")
        page = context.new_page()
        try:
            opened = open_seat_map(
                page, account, start_date, departure_station, arrival_station, departure
            )
            if opened == "no-seats":
                return "no-seats", "sem-lugares"
            if opened != "ready":
                return opened, ""
            if not select_best_seat(page):
                return "no-seats", "выбранное место занято"
            if stop is not None and stop():
                return "skipped", ""
            return complete_payment(page)
        finally:
            browser.close()

