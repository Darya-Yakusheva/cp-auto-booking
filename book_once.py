"""
Book one CP train through the seat map.

This script signs in, selects the 06:45 Porto Campanhã to Lisboa Oriente
train, applies the Passe Ferroviário Verde, and keeps a seat facing the
direction of travel. It confirms the purchase only when the total is
€0.00 and stops when the purchase page does not open.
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


SEARCH_URL = (
    "https://www.cp.pt/pt/resultado-pesquisa"
    "?passageiros=1&selectedClass=2&startDate=2026-10-16"
    "&departureStation=94-2006&arrivalStation=94-31039"
)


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


def select_departure(page: Page) -> None:
    """Select the 06:45 departure.

    Args:
        page: Search results page that lists the departures.
    """
    page.get_by_role(
        "button",
        name=re.compile(r"^Selecionar ida das 06:45\b"),
    ).click()
    page.get_by_role("button", name="Comprar").wait_for(timeout=15_000)


def accept_terms_and_continue(page: Page) -> None:
    """Accept the sales terms and continue to purchase.

    Args:
        page: Page where the 06:45 train is already selected.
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


def _forward_seats(page: Page, state: str, enabled_only: bool) -> Locator:
    """Return seats facing the train for one seat state.

    Args:
        page: Purchase page showing the carriage seat map.
        state: Seat state class suffix, such as free or active.
        enabled_only: Whether disabled seat buttons are excluded.

    Returns:
        Locator for the matching seat buttons. The arrow image decides
        which side is forward: a reversed arrow needs seat--inverted.
    """
    style = page.locator("img[alt='arrow-direction']").get_attribute("style") or ""
    facing = ".seat--inverted" if "rotate(180deg)" in style.replace(" ", "") else ":not(.seat--inverted)"
    enabled = ":not([disabled])" if enabled_only else ""
    return page.locator(f"button.seat.seat--{state}{facing}{enabled}").filter(
        has_not=page.locator(".accessibility-wheelchair, .accessibility-bicycle")
    )


def _advance(page: Page) -> None:
    """Press the purchase step's Avançar button.

    Args:
        page: Purchase page with the current step's continue button.
    """
    page.get_by_role("button", name="Avançar", exact=True).last.click()


def select_forward_seat(page: Page) -> None:
    """Keep a free seat facing the train, then continue.

    Args:
        page: Purchase page showing the carriage seat map.

    Raises:
        SystemExit: The chosen seat does not become selected.
    """
    page.locator("img[alt='arrow-direction']").wait_for(timeout=20_000)
    page.locator("button.seat.seat--active").first.wait_for(timeout=20_000)
    current = _forward_seats(page, "active", enabled_only=False)
    if current.count() > 0:
        number = current.first.locator(".seat-number").inner_text().strip()
        print(f"Место {number} уже по ходу поезда.")
        _advance(page)
        return
    if _forward_seats(page, "free", enabled_only=False).count() == 0:
        number = page.locator("button.seat.seat--active .seat-number").first.inner_text().strip()
        print(f"Места по ходу нет. Оставлено место {number}.")
        _advance(page)
        return
    page.get_by_role("button", name="Alterar lugares").click()
    seat = _forward_seats(page, "free", enabled_only=True)
    seat.first.click()
    try:
        chosen = _forward_seats(page, "active", enabled_only=False)
        chosen.first.wait_for(timeout=10_000)
    except PlaywrightTimeoutError:
        raise SystemExit("Место по ходу поезда не выбралось.")
    number = chosen.first.locator(".seat-number").inner_text().strip()
    print(f"Выбрано место {number} по ходу поезда.")
    _advance(page)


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


def book() -> None:
    """Run one purchase attempt and keep the window until Enter is pressed."""
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=False)
        context = browser.new_context(locale="pt-PT")
        page = context.new_page()
        sign_in(page)
        page.goto(SEARCH_URL, timeout=60_000)
        accept_cookies(page)
        select_departure(page)
        accept_terms_and_continue(page)
        if seats_unavailable(page):
            browser.close()
            return
        apply_green_pass(page)
        select_forward_seat(page)
        proceed_to_payment(page)
        confirm_purchase(page)
        input("Нажми Enter, чтобы закрыть браузер... ")
        browser.close()


if __name__ == "__main__":
    book()