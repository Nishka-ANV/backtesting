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
