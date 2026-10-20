# CP train booking

Books Comboios de Portugal Intercidades reservations with a Passe Ferroviário Verde. The browser runs headless. The script confirms a purchase only when the payable total is `0,00 €`, or when that total is not shown.

`book_once.py` books one passenger in second class. The date, station ids, and departure time are arguments of `book`. It is not a terminal command by itself. `run_schedule.py` calls it from `schedule.json`.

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
```

`CP_LOGIN` and `CP_PASSWORD` are the myCP email and password. `CP_CARD` is the transport card number entered under Informação adicional after selecting Passe Ferroviário Verde.

## Run

From the project directory, with the virtual environment active:

```bash
python run_schedule.py
```

Leave the terminal open. Stop the process with Ctrl+C. The computer has to stay awake: sleep pauses the wait.

The script signs in, accepts cookies, selects the requested train, accepts the sales terms, and applies the rail pass.

- If the results list is open and the requested time is not in it, that departure is skipped until the process is restarted.
- If CP opens the no-seat page, that departure waits `check_interval_minutes`. Another trip whose sale opens during the wait is booked first.
- If the assigned seat faces the direction of travel, the script continues.
- If every carriage is 100% full, the script keeps the assigned seat.
- If a free seat faces that direction, the script selects it. Other carriages that are not full are opened when the current one has none.
- If none does, the script selects any other free seat.
- `Confirmar` is pressed once. If the payable total is shown and is not `0,00 €`, it is not pressed.
- A purchase counts only when the page address contains `sucesso-bilhetes` and the text "ver bilhetes" is visible. The script does not open the tickets.

Any other failure is printed as a traceback. That departure waits out the same pause, and another due trip can run during the wait.

## Schedule

`schedule.json` is the weekly template. `days` lists weekday names. Each day uses the morning and evening slots. `trips.py` turns that into the next future departure in Europe/Lisbon and formats the travel date as `YYYY-MM-DD`.

Booking starts 23 hours, 59 minutes, and 30 seconds before departure. A Monday 06:45 train therefore starts on Sunday at 06:45:30. `Porto` and `Lisbon` in the file are the station names; their CP ids live in `trips.py`.

`stop_minutes_before` ends retries for that departure. `check_interval_minutes` is the pause before the same departure is tried again. A different departure is not held behind that pause. A finished purchase, and a departure that was not listed, stay in memory until that train has left. Restarting the process forgets them sooner, and the weekly lines in `schedule.json` are never deleted.
