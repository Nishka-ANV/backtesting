# backtester

NIFTY options backtester.

- Code: /Volumes/MySSD/nishka/backtester (this repo)
- Data: /Volumes/MySSD/nishka/data (not in git)
- Results: /Volumes/MySSD/nishka/results (not in git)

Paths live in configs/paths.yaml.

## Environment

Python 3.12 virtual environment at ~/.venvs/backtester (kept off the SSD: exFAT cannot hold a venv).

    source ~/.venvs/backtester/bin/activate
    python scripts/show_chain.py 20261202 09:30:00

Recreate it with uv (~/.local/bin/uv):

    ~/.local/bin/uv venv --python 3.12 ~/.venvs/backtester
    ~/.local/bin/uv pip install --python ~/.venvs/backtester/bin/python -r requirements.txt

## Contract lists (ERP masters)

    python scripts/build_contracts.py 2026-12

Downloads NSE F&O contract masters from the ERP (configs/erp.json; token from $ERP_AUTH_TOKEN
or the token file) into /Volumes/MySSD/nishka/masters, then writes every live NIFTY and
BANKNIFTY future and option per trading day to /Volumes/MySSD/nishka/contracts/YYYYMM/.
The master dated D is used for the next session; weekdays with no master are holidays.
