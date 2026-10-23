"""
Send booking notices to Telegram.

The bot token and chat id come from the environment. load_dotenv reads the
project .env file into that environment. os.getenv then reads one variable.
"""

import os
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

from dotenv import load_dotenv

from trips import LISBON

load_dotenv()

NOTICE_PAUSE = timedelta(hours=1)
"""timedelta: Shortest gap between repeated Telegram notices for one departure."""

REQUEST_TIMEOUT = 5
"""int: Seconds to wait for Telegram. Docker stops the process 10 seconds after SIGTERM."""

_warned = False


def notify(text: str) -> None:
    """Send one Telegram message when the bot is configured.

    Args:
        text: Message body. Secrets are not included.
    """
    global _warned
    token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "")
    if not token or not chat_id:
        if not _warned:
            print(
                "Telegram не настроен, сообщения только в терминале.\n"
                "Для настройки используйте файл .env "
                "и заполните переменные TELEGRAM_BOT_TOKEN и TELEGRAM_CHAT_ID."
            )
            _warned = True
        return
    body = urllib.parse.urlencode({"chat_id": chat_id, "text": text}).encode()
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=body,
    )
    try:
        urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT)
    except Exception:
        print("Не удалось отправить сообщение в Telegram.")


def notify_hourly(
    sent: dict[tuple[datetime, str], datetime],
    departure: datetime,
    kind: str,
    text: str,
) -> None:
    """Send a repeated notice at most once per hour for one departure.

    Args:
        sent: Last time each departure and notice kind was sent.
        departure: Train departure this notice belongs to.
        kind: Notice kind, such as "no-seats" or "failed".
        text: Message body.
    """
    now = datetime.now(LISBON)
    key = (departure, kind)
    last = sent.get(key)
    if last is not None and now - last < NOTICE_PAUSE:
        return
    sent[key] = now
    notify(text)


def forget_notices(sent: dict[tuple[datetime, str], datetime], now: datetime) -> None:
    """Drop notices for departures that can no longer be selected.

    Args:
        sent: Last time each departure and notice kind was sent.
        now: Current moment in Europe/Lisbon.
    """
    for departure, kind in list(sent):
        if departure <= now:
            del sent[(departure, kind)]
