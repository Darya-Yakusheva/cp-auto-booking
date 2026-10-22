# CP train booking

Books Comboios de Portugal Intercidades reservations with a Passe Ferroviário Verde. The browser runs headless. The script confirms a purchase only when the payable total is `0,00 €`, or when that total is not shown.

`book_once.py` books one passenger in second class. The date, station ids, and departure time are arguments of `book`. It is not a terminal command by itself. `run_schedule.py` calls it from the file named by `SCHEDULE_PATH`.

## Setup

Python 3.12 and a virtual environment:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
```

Create a `.env` file in the project directory. It is ignored by git.

```
CP_LOGIN=
CP_PASSWORD=
CP_CARD=
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
CLOSED_PATH=closed.json
SCHEDULE_PATH=schedule.json
```

`CP_LOGIN` and `CP_PASSWORD` are the myCP email and password. `CP_CARD` is the transport card number entered under Informação adicional after selecting Passe Ferroviário Verde.

`TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` are optional. When both are set, Telegram receives the next booking, the moment a first attempt starts, a successful purchase, a train missing from the timetable, a confirmation whose success page did not open, and at most one notice per hour when seats are unavailable or an attempt fails. The terminal still prints every step. Without the two values, messages stay in the terminal only.

`CLOSED_PATH` is optional. When it is omitted, closed departures are stored in `closed.json` next to the process. `SCHEDULE_PATH` is optional. When it is omitted, the schedule is read from `schedule.json`.

## Run

From the project directory, with the virtual environment active:

```bash
python run_schedule.py
```

Leave the terminal open. Stop the process with Ctrl+C. The computer has to stay awake: sleep pauses the wait.

The script signs in, accepts cookies, selects the requested train, accepts the sales terms, and applies the rail pass.

- If the results list is open and the requested time is not in it, that departure is closed as `missing` and is not tried again until the train has left.
- If CP opens the no-seat page, that departure waits `check_interval_minutes`. Another trip whose sale opens during the wait is booked first.
- If every carriage is 100% full, the script keeps the assigned seat.
- If that seat already has a socket and faces the direction of travel, the script keeps it without opening the seat editor.
- Otherwise the assigned seat is remembered. Carriages that are not 100% full are opened once, and the seat is replaced only by a better one. The order is: a socket facing forward, a socket facing backward, a window seat facing forward, a window seat facing backward, an aisle seat facing forward, then any remaining aisle seat. Window seats are the first and last rows of the map. A socket is the power mark on the seat. Wheelchair and bicycle seats are skipped.
- If nothing better is free, the remembered seat is selected again and saved.
- If editing finds no free seat, the attempt stops and the departure is retried after the pause.
- `Confirmar` is pressed once. If the payable total is shown and is not `0,00 €`, it is not pressed.
- A purchase counts only when the page address contains `sucesso-bilhetes` and the text "ver bilhetes" is visible. The script does not open the tickets. If Confirmar was pressed and that page is not recognized, the departure is closed as `unconfirmed` and is not retried. The notice includes the page address. Delete that line from the closed file only after checking that CP did not issue the ticket.

Any other failure is printed as a traceback. That departure waits out the same pause, and another due trip can run during the wait.

## Schedule

The schedule file is the weekly template. `SCHEDULE_PATH` names it, and `schedule.json` is used when that variable is unset. `days` lists weekday names. Each day uses whichever of the morning and evening blocks is present. A missing block is skipped. An empty block is still read and must contain a station and a departure time. `trips.py` turns that into the next future departure in Europe/Lisbon and formats the travel date as `YYYY-MM-DD`. If the file describes no trips, the scheduler stops.

Booking starts 23 hours, 59 minutes, and 30 seconds before departure. A Monday 06:45 train therefore starts on Sunday at 06:45:30. `Porto` and `Lisbon` in the file are the station names; their CP ids live in `trips.py`.

`stop_minutes_before` ends retries for that departure. `check_interval_minutes` is the pause before the same departure is tried again. A different departure is not held behind that pause. A finished purchase, a departure that was not listed, and a confirmation whose success page did not open are written to the closed file until that train has left. Restarting the process keeps them. The weekly lines in `schedule.json` are never deleted.

In Docker, mount that file on a volume and point `CLOSED_PATH` at the mounted path. A new container with an empty file can buy a ticket that was already bought.
