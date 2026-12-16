"""
Clean raw NIFTY tick data into /Volumes/MySSD/nishka/clean_v1/<day>/ (raw files are only read).

    python scripts/clean_day.py 20261202
    python scripts/clean_day.py all            # every day that has an option tick file

Rules and outputs are described in src/backtester/clean.py.
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from backtester.clean import clean_day  # noqa: E402
from backtester.data import available_days, load_paths  # noqa: E402


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("day", help="YYYYMMDD or 'all'")
    p.add_argument("--threads", type=int, default=8)
    a = p.parse_args()

    days = available_days() if a.day == "all" else [a.day]
    for day in days:
        # the token list recorded with the raw data: which contracts were subscribed that day
        tokens = Path(load_paths()["data_dir"]) / f"nifty_{day}_tokens.csv"
        out = clean_day(day, contracts_csv=tokens, threads=a.threads)
        print((out / "report.txt").read_text())


if __name__ == "__main__":
    main()
