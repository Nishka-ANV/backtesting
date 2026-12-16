"""
Download the contract masters for a backtesting month from the ERP and build the
NIFTY + BANKNIFTY contract list (futures and the whole option chain) per trading day.

    python scripts/build_contracts.py 2026-12
    python scripts/build_contracts.py 2026-11 --holidays configs/nse_holidays.txt
    python scripts/build_contracts.py 2026-12 --no-download     # use masters already in masters_dir

Output (paths from configs/erp.json):
    masters_dir/NSE_FO_contract_DDMMYYYY.csv.gz          masters as downloaded, never modified
    contracts_dir/YYYYMM/contracts_YYYYMMDD.csv          one contract list per trading day
    contracts_dir/YYYYMM/contracts_YYYYMM.csv            all days of the month together

The ERP token comes from $ERP_AUTH_TOKEN or the token file in configs/erp.json.
"""

import argparse
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from backtester.contracts import (  # noqa: E402
    build_contracts, download_range, inferred_holidays, load_config, master_for_trade_date, summarize,
    trading_days, write_contracts,
)


def read_holidays(path):
    if not path:
        return []
    out = []
    for line in Path(path).read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            out.append(date.fromisoformat(line))
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("month", help="YYYY-MM")
    p.add_argument("--holidays", help="text file with one YYYY-MM-DD holiday per line")
    p.add_argument("--no-download", action="store_true", help="only use masters already downloaded")
    p.add_argument("--through", help="last trade date to build (YYYY-MM-DD); default: month end or today")
    a = p.parse_args()

    cfg = load_config()
    y, m = map(int, a.month.split("-"))
    last = date.fromisoformat(a.through) if a.through else date.today()
    weekdays = [d for d in trading_days(y, m, read_holidays(a.holidays)) if d <= last]
    out_dir = Path(cfg["contracts_dir"]) / f"{y:04d}{m:02d}"

    if not a.no_download and weekdays:
        # every master from a week before the month to its end: the first day needs the previous session's master
        print(f"Downloading masters to {cfg['masters_dir']}")
        download_range(weekdays[0] - timedelta(days=int(cfg["master_lookback_days"])), weekdays[-1], cfg)
    holidays = inferred_holidays(weekdays[0], weekdays[-1], cfg) if weekdays else []
    days = [d for d in weekdays if d not in holidays]
    if holidays:
        print(f"No master published for {', '.join(map(str, holidays))}: treated as exchange holidays")

    print(f"Backtesting month {a.month}: {len(days)} trading days, symbols {', '.join(cfg['symbols'])}")
    all_rows, missing = [], []
    for d in days:
        try:
            master = master_for_trade_date(d, cfg, download=not a.no_download)
        except FileNotFoundError as e:
            print(f"{d}  SKIPPED: {e}")
            missing.append(d)
            continue
        cs = build_contracts(d, master, cfg["symbols"])
        path = write_contracts(cs, out_dir / f"contracts_{d:%Y%m%d}.csv")
        all_rows.extend(cs)
        print(f"{d}  {master.name} -> {path.name}  {len(cs)} contracts")
        print(summarize(cs))

    if all_rows:
        path = write_contracts(all_rows, out_dir / f"contracts_{y:04d}{m:02d}.csv")
        print(f"\nmonth file: {path}  ({len(all_rows)} rows)")
    if missing:
        print(f"no master for: {', '.join(map(str, missing))}")


if __name__ == "__main__":
    main()
