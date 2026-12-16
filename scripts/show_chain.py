"""
Print the NIFTY option chain at a chosen time, straight from the raw CSVs.

    python3 scripts/show_chain.py 20261202 10:30:00
    python3 scripts/show_chain.py 20261202 10:30:00 --expiry 2026-12-15 --width 8

Columns per side: bid, ask, ltp, OI. The ATM row (strike nearest spot) is marked with *.
"""

import argparse
import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from backtester.data import chain_at, load_contracts  # noqa: E402


def fmt(x, width=8, dec=2):
    if x is None:
        return "-".rjust(width)
    return f"{x:{width}.{dec}f}" if isinstance(x, float) else f"{x:{width}d}"


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("day", help="trading day, YYYYMMDD")
    p.add_argument("time", help="HH:MM:SS")
    p.add_argument("--expiry", help="YYYY-MM-DD (default: nearest expiry)")
    p.add_argument("--width", type=int, default=10, help="strikes to show each side of ATM")
    a = p.parse_args()

    at = datetime.strptime(f"{a.day} {a.time}", "%Y%m%d %H:%M:%S")
    contracts = load_contracts(a.day)
    expiries = sorted({c.expiry for c in contracts.values() if c.instrument == "OPTIDX"})
    expiry = date.fromisoformat(a.expiry) if a.expiry else expiries[0]

    ticks, spot = chain_at(a.day, at)

    # rows[strike] = {"CE": tick, "PE": tick}
    rows = {}
    for t in ticks.values():
        if t.expiry == expiry:
            rows.setdefault(t.strike, {})[t.option_type] = t
    if not rows:
        sys.exit(f"no ticks for expiry {expiry} up to {at}")

    strikes = sorted(rows)
    atm = min(strikes, key=lambda k: abs(k - spot)) if spot else strikes[len(strikes) // 2]
    i = strikes.index(atm)
    shown = strikes[max(0, i - a.width): i + a.width + 1]

    print(f"NIFTY chain  {at}  expiry {expiry}  spot {spot}  ATM {atm:.0f}   (expiries: {', '.join(map(str, expiries))})")
    head = f"{'CE bid':>8} {'CE ask':>8} {'CE ltp':>8} {'CE OI':>10} | {'strike':>8}  | {'PE bid':>8} {'PE ask':>8} {'PE ltp':>8} {'PE OI':>10}"
    print(head)
    print("-" * len(head))
    for k in shown:
        ce, pe = rows[k].get("CE"), rows[k].get("PE")
        left = " ".join([fmt(ce and ce.best_bid), fmt(ce and ce.best_ask), fmt(ce and ce.ltp), fmt(ce and ce.oi, 10)])
        right = " ".join([fmt(pe and pe.best_bid), fmt(pe and pe.best_ask), fmt(pe and pe.ltp), fmt(pe and pe.oi, 10)])
        mark = "*" if k == atm else " "
        print(f"{left} | {k:8.0f}{mark} | {right}")


if __name__ == "__main__":
    main()
