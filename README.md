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
ADMIN_TELEGRAM_CHAT_ID=
CLOSED_PATH=closed.json
SCHEDULE_PATH=schedule.json
```

`CP_LOGIN` and `CP_PASSWORD` are the myCP email and password. `CP_CARD` is the transport card number entered under Informação adicional after selecting Passe Ferroviário Verde.

`TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` are optional. When both are set, Telegram receives a notice when the script starts, when it is stopped with Ctrl+C or `docker compose stop`, and when it crashes. It also receives the next booking, the moment a first attempt starts, a successful purchase, a train missing from the timetable, a confirmation whose success page did not open, the chosen seat, and at most one notice per hour when seats are unavailable or an attempt fails. `ADMIN_TELEGRAM_CHAT_ID` is optional. When it is set, the admin chat receives every notice as well. The terminal still prints every step. Without the token and the user chat id, messages stay in the terminal only. A kill that does not let the process run any code, such as `docker kill`, sends no stop notice.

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
- If that seat already has a socket, faces the direction of travel, and does not face another passenger, the script keeps it without opening the seat editor.
- Otherwise the assigned seat is remembered. Carriages that are not 100% full are opened once, and the seat is replaced only by a better one. A seat that faces another passenger ranks below every seat that does not. Within each group the order is a socket facing forward, a socket facing backward, a window seat facing forward, a window seat facing backward, an aisle seat facing forward, then an aisle seat facing backward. Window seats are the first and last rows of the map. A socket is the power mark on the seat. Wheelchair and bicycle seats are skipped.
- If nothing better is free, the remembered seat is selected again and saved.
- If editing finds no free seat, that departure is reported as having no seats. The next attempt starts as soon as the browser closes.
- `Confirmar` is pressed once. If the payable total is shown and is not `0,00 €`, it is not pressed.
- A purchase counts when the page address contains `sucesso-bilhetes`. The script does not open the tickets. If Confirmar was pressed and that address did not open, the departure is closed as `unconfirmed` and is not retried. The notice includes the page address. Delete that line from the closed file only after checking that CP did not issue the ticket.

Any other failure is printed as a traceback. The next attempt starts as soon as the browser closes.

## Schedule

The schedule file is the weekly template. `SCHEDULE_PATH` names it, and `schedule.json` is used when that variable is unset. `days` lists weekday names. Each day uses whichever of the morning and evening blocks is present. A missing block is skipped. An empty block is still read and must contain a station and a departure time. `trips.py` turns that into the next future departure in Europe/Lisbon and formats the travel date as `YYYY-MM-DD`. If the file describes no trips, the scheduler stops.

Booking starts 23 hours, 59 minutes, and 30 seconds before departure. A Monday 06:45 train therefore starts on Sunday at 06:45:30. Station names in the file are the full names from `trips.py`, such as `Porto Campanhã` and `Lisboa Santa Apolónia`. Their CP ids live in `trips.py`.

`stop_minutes_before` ends retries for that departure. `check_interval_minutes` is the pause after the sem-lugares page. Any other failed attempt starts again as soon as the browser closes. A different departure is not held behind the sem-lugares pause. A finished purchase, a departure that was not listed, and a confirmation whose success page did not open are written to the closed file until that train has left. Restarting the process keeps them. The weekly lines in `schedule.json` are never deleted.

## One-off trip

The Telegram menu has a button, `Добавить разовую поездку`. The next message is one line: the travel date, origin, destination, and departure time, as in `2026-12-28 Porto Campanhã Lisboa Santa Apolónia 06:36`. The stations are `Porto Campanhã`, `Lisboa Santa Apolónia`, `Lisboa Oriente`, and `Coimbra-B`. The trip is saved in the file named by `ONCE_PATH`, or in `once.json` when that variable is unset. Sale opens 23 hours, 59 minutes, and 30 seconds before departure, and the weekly `stop_minutes_before` ends retries. The trip appears in `Посмотреть расписание`. `Пропустить поездку` closes it the same way as a weekly departure. The saved line stays in the file.

## Docker

`Dockerfile` builds an image from the Playwright Python image `v1.64.0-noble`. Noble is Ubuntu 24.04 and includes Python 3.12, which the pinned packages require. The Playwright version matches `requirements.txt`, and the image already contains Chromium. The container command is `python run_schedule.py`. `.dockerignore` keeps `.env`, `.venv`, `local/`, and the root `closed.json` out of the image.

`docker-compose.yml` runs one service. `restart: unless-stopped` starts it again after a crash or a server reboot, and leaves it stopped after `docker compose stop`. `docker compose start` runs the script again. No incoming ports are required.

Compose sets `SCHEDULE_PATH=/app/schedule.json`, `CLOSED_PATH=/data/closed.json`, and `ONCE_PATH=/data/once.json`. Those values replace the paths in `.env`. The host file `schedule.json` is mounted read-only at `/app/schedule.json`. Closed departures are stored in `data/closed.json` on the host, and one-off trips in `data/once.json`. Both files live under `data`, which is mounted at `/data`. Docker creates the `data` directory on the first start. The script creates `closed.json` the first time it closes a departure, and `once.json` the first time a one-off trip is saved. Copy an existing root `closed.json` to `data/closed.json` before that first start. An empty file lets the container buy a ticket that was already bought.

From the project directory, with `.env` and `schedule.json` present:

```bash
docker compose up -d --build
docker compose logs -f
docker compose stop
docker compose start
```

`docker compose up` without `-d` stays attached. Ctrl+C stops that run. After `-d`, stop the container with `docker compose stop`. The machine needs about 1 GB of free memory for Chromium.

## Pair booking

`run_together.py` books two passengers on trains listed by date, not on the weekly template. `together.example.json` is the sample. Copy it to `together.json` and put the real trips there. `together.json` and `together_state.json` are ignored by git.

Person 1 uses `CP_LOGIN`, `CP_PASSWORD`, and `CP_CARD`. Person 2 uses `CP_LOGIN_2`, `CP_PASSWORD_2`, and `CP_CARD_2`. Both cards have to be set before the run. The second account is read only when person 2 is about to be bought.

Each trip has `date` as `YYYY-MM-DD`, `departure` as `HH:MM`, and `origin` and `destination` as full station names from `trips.py`, such as `Porto Campanhã` or `Lisboa Santa Apolónia`. `stop_minutes_before` ends retries. `check_interval_minutes` is the pause after sem-lugares. Any other attempt that did not buy a ticket starts again as soon as the browser closes. Booking starts 23 hours, 59 minutes, and 30 seconds before departure, the same moment as the weekly script.

From the project directory, with the virtual environment active:

```bash
python run_together.py --preview together.json
python run_together.py --buy together.json
```

`--preview` opens two visible windows for the first trip only and stops before payment. The sale has to be open already, or the site will not show seats. `--buy` waits until the sale opens, buys person 1, then buys person 2 on the seat saved next to them. If no pair is free, person 1 takes the best single seat and person 2 takes the best remaining seat. Progress is written to `together_state.json`, so a restart does not buy person 1 again. A passenger left unconfirmed is not bought again. Leave the terminal open. Sleep pauses the wait.

Do not leave `run_schedule.py` running for the same train. It would buy person 1's account at the same opening time.
