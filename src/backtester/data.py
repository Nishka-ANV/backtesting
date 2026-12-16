"""
Reading the raw NIFTY CSV files for one trading day.

Files used (all in data_dir, D = YYYYMMDD):
    nifty_D_tokens.csv          contract list: token -> symbol, expiry, strike, CE/PE, lot size
    nifty_option_ticks_D.csv    every option book update of the day (5-level bid/ask)
    nifty_futures_D.csv         every futures book update of the day

The tick files are several GB, so they are never loaded whole: we stream them
row by row with the standard csv module and keep only what we need.

Uses the Python standard library only.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parents[2]
PATHS_FILE = REPO_ROOT / "configs" / "paths.yaml"

TS_FORMAT = "%Y-%m-%d %H:%M:%S.%f"  # e.g. 2026-12-02 09:15:00.499
LEVELS = 5  # the feed carries 5 levels of bid and ask


# --------------------------------------------------------------------------
# paths
# --------------------------------------------------------------------------

def load_paths(path: Path = PATHS_FILE) -> Dict[str, Path]:
    """Read configs/paths.yaml. It only holds 'key: value' lines, so no YAML library is needed."""
    out = {}
    for line in path.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if ":" in line:
            key, value = line.split(":", 1)
            out[key.strip()] = Path(value.strip())
    return out


def day_file(kind: str, day: str, data_dir: Optional[Path] = None) -> Path:
    """Path of one raw file. kind is 'tokens', 'options' or 'futures'; day is 'YYYYMMDD'."""
    data_dir = data_dir or load_paths()["data_dir"]
    names = {
        "tokens": f"nifty_{day}_tokens.csv",
        "options": f"nifty_option_ticks_{day}.csv",
        "futures": f"nifty_futures_{day}.csv",
    }
    return data_dir / names[kind]


def available_days(data_dir: Optional[Path] = None) -> List[str]:
    """All days that have an option tick file, as 'YYYYMMDD', sorted."""
    data_dir = data_dir or load_paths()["data_dir"]
    days = [p.name[len("nifty_option_ticks_"):-len(".csv")]
            for p in data_dir.glob("nifty_option_ticks_*.csv")]
    return sorted(d for d in days if d.isdigit())


# --------------------------------------------------------------------------
# small parsers: empty CSV cells become None
# --------------------------------------------------------------------------

def _float(s: str) -> Optional[float]:
    return float(s) if s not in ("", None) else None


def _int(s: str) -> Optional[int]:
    return int(float(s)) if s not in ("", None) else None


def _ts(s: str) -> Optional[datetime]:
    if not s:
        return None
    return datetime.strptime(s, TS_FORMAT) if "." in s else datetime.strptime(s, "%Y-%m-%d %H:%M:%S")


def _book(row: dict, prefix: str = "") -> Tuple[List[Tuple[float, int]], List[Tuple[float, int]]]:
    """Bid and ask levels as lists of (price, qty). Empty levels (price 0, qty 0) are dropped."""
    bids, asks = [], []
    for i in range(1, LEVELS + 1):
        bp, bq = _float(row[f"{prefix}bid_{i}"]), _int(row[f"{prefix}bid_qty_{i}"])
        ap, aq = _float(row[f"{prefix}ask_{i}"]), _int(row[f"{prefix}ask_qty_{i}"])
        if bp and bq:
            bids.append((bp, bq))
        if ap and aq:
            asks.append((ap, aq))
    return bids, asks


# --------------------------------------------------------------------------
# contracts
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Contract:
    token: int
    instrument: str          # FUTIDX or OPTIDX
    symbol: str              # e.g. NIFTY26D0825000CE
    expiry: date
    strike: Optional[float]  # None for futures
    option_type: Optional[str]  # CE / PE, None for futures
    lot_size: int
    leg: str                 # 'current' or 'far' expiry


def load_contracts(day: str, data_dir: Optional[Path] = None) -> Dict[int, Contract]:
    """token -> Contract for every instrument recorded that day."""
    out = {}
    with open(day_file("tokens", day, data_dir), newline="") as f:
        for r in csv.DictReader(f):
            c = Contract(
                token=int(r["token"]),
                instrument=r["instrument"],
                symbol=r["symbol"],
                expiry=date.fromisoformat(r["expiry"]),
                strike=_float(r["strike"]),
                option_type=r["option_type"] or None,
                lot_size=int(r["lot_size"]),
                leg=r["leg"].strip(),
            )
            out[c.token] = c
    return out


# --------------------------------------------------------------------------
# ticks
# --------------------------------------------------------------------------

@dataclass
class Tick:
    """One book update for one instrument."""
    ts: datetime
    token: int
    symbol: str
    expiry: date
    strike: Optional[float]
    option_type: Optional[str]
    ltp: Optional[float]
    last_trade_qty: Optional[int]
    volume: Optional[int]
    oi: Optional[int]
    bids: List[Tuple[float, int]]   # best first
    asks: List[Tuple[float, int]]   # best first
    spot: Optional[float] = None    # NIFTY spot at that moment (options file only)

    @property
    def best_bid(self) -> Optional[float]:
        return self.bids[0][0] if self.bids else None

    @property
    def best_ask(self) -> Optional[float]:
        return self.asks[0][0] if self.asks else None

    @property
    def mid(self) -> Optional[float]:
        if self.bids and self.asks:
            return (self.bids[0][0] + self.asks[0][0]) / 2
        return None


def iter_option_ticks(day: str, start: Optional[datetime] = None, end: Optional[datetime] = None,
                      data_dir: Optional[Path] = None) -> Iterator[Tick]:
    """Stream option ticks in file (time) order, optionally only those with start <= ts <= end."""
    with open(day_file("options", day, data_dir), newline="") as f:
        for r in csv.DictReader(f):
            ts = _ts(r["timestamp"])
            if start and ts < start:
                continue
            if end and ts > end:
                break  # the file is in time order, so nothing later can match
            bids, asks = _book(r)
            yield Tick(
                ts=ts, token=int(r["token"]), symbol=r["symbol"],
                expiry=date.fromisoformat(r["expiry"]), strike=_float(r["strike"]),
                option_type=r["option_type"], ltp=_float(r["ltp"]),
                last_trade_qty=_int(r["last_trade_qty"]), volume=_int(r["volume"]), oi=_int(r["oi"]),
                bids=bids, asks=asks, spot=_float(r["spot"]),
            )


def iter_futures_ticks(day: str, start: Optional[datetime] = None, end: Optional[datetime] = None,
                       data_dir: Optional[Path] = None) -> Iterator[Tick]:
    """Stream futures ticks in time order (both the current and far month contract)."""
    with open(day_file("futures", day, data_dir), newline="") as f:
        for r in csv.DictReader(f):
            ts = _ts(r["timestamp"])
            if start and ts < start:
                continue
            if end and ts > end:
                break
            bids, asks = _book(r)
            yield Tick(
                ts=ts, token=int(r["token"]), symbol=r["symbol"],
                expiry=date.fromisoformat(r["expiry"]), strike=None, option_type=None,
                ltp=_float(r["ltp"]), last_trade_qty=_int(r["last_trade_qty"]),
                volume=_int(r["volume"]), oi=_int(r["oi"]), bids=bids, asks=asks,
            )


# --------------------------------------------------------------------------
# option chain snapshot
# --------------------------------------------------------------------------

def chain_at(day: str, at: datetime, data_dir: Optional[Path] = None) -> Tuple[Dict[int, Tick], Optional[float]]:
    """
    The latest tick of every option contract at time `at`, plus the latest spot.

    Reads the options file from 09:15 up to `at`, keeping only the last update per token.
    A contract that has not updated yet today is simply absent.
    """
    latest: Dict[int, Tick] = {}
    spot = None
    for t in iter_option_ticks(day, end=at, data_dir=data_dir):
        latest[t.token] = t
        if t.spot is not None:
            spot = t.spot
    return latest, spot
