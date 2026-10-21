"""
Book one CP train through the seat map.

This script signs in, selects the requested departure, applies the Passe
Ferroviário Verde, and keeps a seat facing the direction of travel. It
confirms the purchase only when the total is €0.00 and stops when the
purchase page does not open.
"""

import os
import re

from dotenv import load_dotenv
from playwright.sync_api import (
    Error as PlaywrightError,
    Locator,
    Page,
    TimeoutError as PlaywrightTimeoutError,
    sync_playwright,
)

load_dotenv()


def sign_in(page: Page) -> None:
    """Sign in to CP before searching for a train.

    Args:
        page: Browser page used for the whole booking.
    """
    login = os.environ["CP_LOGIN"]
    password = os.environ["CP_PASSWORD"]
    page.goto("https://www.cp.pt/pt/mycp", timeout=60_000)
    accept_cookies(page)
    password_box = page.locator("input[type='password']")
    try:
        password_box.wait_for(timeout=8_000)
    except PlaywrightTimeoutError:
        page.get_by_role(
            "link",
            name=re.compile(r"Iniciar sessão|Entrar", re.IGNORECASE),
        ).click()
        password_box.wait_for(timeout=20_000)
    accept_cookies(page)
    form = page.locator("form").filter(has=password_box).last
    form.locator("input:not([type='password']):not([type='hidden'])").first.fill(login)
    form.locator("input[type='password']").fill(password)
    page.get_by_role("button", name="Entrar agora").click()
    try:
        page.wait_for_url(re.compile(r"www\.cp\.pt/pt"), timeout=30_000)
    except PlaywrightError:
        page.goto("https://www.cp.pt/pt/mycp", timeout=60_000)
    if password_box.is_visible():
        raise SystemExit("CP sign-in did not finish. The login form is still open.")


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
        print("Мест нет. Попытка остановлена, повторим позже.")
        return True
    return False


def apply_green_pass(page: Page) -> None:
    """Select the rail pass and continue.

    Args:
        page: Passenger page at /pt/compra-online.

    Raises:
        SystemExit: CP_CARD is missing from the environment.
    """
    card = os.environ.get("CP_CARD", "")
    if not card:
        raise SystemExit("В .env нет CP_CARD.")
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


def _seats(page: Page, state: str, forward_only: bool, enabled_only: bool = False) -> Locator:
    """Return seat buttons in the open carriage.

    Args:
        page: Purchase page showing the carriage seat map.
        state: Seat state class suffix, such as free or active.
        forward_only: Whether the seat must face the direction of travel.
        enabled_only: Whether disabled seat buttons are excluded.

    Returns:
        Locator for the matching seat buttons. A reversed arrow needs
        seat--inverted.
    """
    facing = ""
    if forward_only:
        style = page.locator(
            ".seating-map__attribute-direction img[alt='arrow-direction']"
        ).first.get_attribute("style") or ""
        facing = ".seat--inverted" if "rotate(180deg)" in style.replace(" ", "") else ":not(.seat--inverted)"
    enabled = ":not([disabled])" if enabled_only else ""
    return page.locator(f"button.seat.seat--{state}{facing}{enabled}:not(.clean-seat)").filter(
        has_not=page.locator(".accessibility-wheelchair, .accessibility-bicycle")
    )


def _advance(page: Page) -> None:
    """Press the purchase step's Avançar button.

    Args:
        page: Purchase page with the current step's continue button.
    """
    page.get_by_role("button", name="Avançar", exact=True).last.click()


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
    label = carriage.get_attribute("aria-label") or ""
    number = label.split(",")[0]
    carriage.click()
    page.get_by_role(
        "option",
        name=re.compile(rf"^{re.escape(number)},"),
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


def _save_seat(page: Page, seat: Locator, faces_forward: bool) -> None:
    """Select one seat and save the change.

    Args:
        page: Seat map in edit mode.
        seat: Enabled free seat button to select.
        faces_forward: Whether this seat faces the direction of travel.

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
    label = page.locator("button.carriage-item[aria-selected='true']").get_attribute("aria-label") or ""
    direction = "По ходу поезда" if faces_forward else "Против хода поезда"
    print(f"Выбрано место {number}, {label}. {direction}.")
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


def select_best_seat(page: Page) -> bool:
    """Choose the best available seat, then continue.

    Every carriage is checked before seat editing starts. A full train keeps
    the assigned seat. Otherwise the script looks for a free forward seat,
    then any free seat.

    Args:
        page: Purchase page showing the carriage seat map.

    Returns:
        False when seat editing found no free seat. The caller retries later.

    Raises:
        SystemExit: The chosen seat does not become selected or saved.
    """
    page.locator(
        ".seating-map__attribute-direction img[alt='arrow-direction']"
    ).first.wait_for(timeout=20_000)
    active = page.locator("button.seat.seat--active:not(.clean-seat)")
    active.first.wait_for(timeout=20_000)
    current = _seats(page, "active", forward_only=True)
    if current.count() > 0:
        number = _seat_number(current.first)
        print(f"Место {number} уже по ходу поезда.")
        _advance(page)
        return True
    if _train_is_full(page):
        number = _seat_number(active.first)
        print(f"Оставлено место {number}: весь остальной поезд занят.")
        _advance(page)
        return True
    page.get_by_role("button", name="Alterar lugares").click()
    page.get_by_role("button", name="Guardar novos lugares").wait_for(timeout=15_000)
    carriages = page.get_by_role("listbox").get_by_role("option", disabled=False)
    for forward_only in (True, False):
        for index in range(carriages.count()):
            _open_carriage(page, carriages.nth(index))
            seats = _seats(page, "free", forward_only, enabled_only=True)
            if seats.count() == 0:
                continue
            _save_seat(page, seats.first, forward_only)
            _advance(page)
            return True
    print("Свободного места нет. Попытка остановлена, повторим позже.")
    return False


def proceed_to_payment(page: Page) -> None:
    """Open the payment step.

    Args:
        page: Review page shown after the seat was accepted.
    """
    page.get_by_role("button", name="Avançar para pagamento").click()


def confirm_purchase(page: Page) -> None:
    """Confirm the purchase when the payable total is zero.

    Args:
        page: Payment page with the final total.

    Raises:
        SystemExit: The payable total is shown and is not exactly €0.00, so
            Confirmar is not pressed.
    """
    page.get_by_role("button", name="Confirmar").wait_for(timeout=20_000)
    total = page.locator(".modal-container-card-info__total-value").last
    try:
        total.wait_for(timeout=10_000)
    except PlaywrightTimeoutError:
        page.get_by_role("button", name="Confirmar").click()
        return
    shown = " ".join(total.inner_text().split())
    if not re.fullmatch(r"0,00\s*€", shown):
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


def book(start_date: str, departure_station: str, arrival_station: str, departure: str) -> bool | None:
    """Run one purchase attempt in a hidden browser.

    Args:
        start_date: Travel date as YYYY-MM-DD.
        departure_station: CP id of the origin station.
        arrival_station: CP id of the destination station.
        departure: Departure time as HH:MM.

    Returns:
        True when the success page shows Ver bilhetes. False when CP shows
        the no-seat page or the ticket page does not appear. None when the
        requested departure time is not in the results.
    """
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(locale="pt-PT")
        page = context.new_page()
        try:
            sign_in(page)
            page.goto(search_url(start_date, departure_station, arrival_station), timeout=60_000)
            accept_cookies(page)
            if not select_departure(page, departure):
                return None
            accept_terms_and_continue(page)
            if seats_unavailable(page):
                return False
            apply_green_pass(page)
            if not select_best_seat(page):
                return False
            proceed_to_payment(page)
            confirm_purchase(page)
            return purchase_confirmed(page)
        finally:
            browser.close()

