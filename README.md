# CP train booking

Books one Comboios de Portugal Intercidades reservation with a Passe Ferroviário Verde. The browser stays visible. The script confirms the purchase only when the payable total is `0,00 €`.

`book_once.py` uses the search link written in that file: 16 October 2026, 06:45, Porto Campanhã to Lisboa Oriente, one passenger, second class.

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

```bash
python book_once.py
```

The script signs in, accepts cookies, selects the 06:45 train, accepts the sales terms, and applies the rail pass.

- If CP opens the no-seat page, the attempt stops. The browser closes.
- If the assigned seat faces the direction of travel, the script continues.
- If a free seat faces that direction, the script selects it.
- If none does, the script keeps the seat CP assigned.
- `Confirmar` is pressed once. If the payable total is shown and is not `0,00 €`, it is not pressed.

The window stays open until you press Enter in the terminal.

## Schedule files

`schedule.json` describes the Monday and Thursday commute: 06:45 Porto Campanhã to Lisboa Oriente, and 19:39 back. `trips.py` loads that file into trip objects. `book_once.py` does not read them yet.
