"""
Contract masters from the ERP, and the option-chain contract list built from them.

Steps
-----
1. Download: the ERP file service returns NSE's daily F&O contract master
   (NSE_FO_contract_DDMMYYYY.csv.gz). We POST {outer, segment, path, filename}
   with an `auth-token` header. The reply is either the raw gzip file or a JSON
   envelope carrying it base64-encoded. Files are saved unchanged to masters_dir
   and reused if already there.
2. Pick the master for a trade date: the master dated `master_lag_days` before
   the trade date, falling back to earlier dates up to `master_lookback_days`.
   NSE publishes the master dated D after the session of D, for trading on the
   next session: e.g. NSE_FO_contract_30112026 still lists the 2026-12-01 expiry,
   NSE_FO_contract_01122026 no longer does. So a Monday uses Friday's master.
   A weekday with no master of its own had no session (holiday).
3. Build the contract list: every live NIFTY and BANKNIFTY index future and index
   option (all expiries, all strikes, CE and PE) on that trade date, written to
   contracts_dir/YYYYMM/contracts_YYYYMMDD.csv, plus one file for the whole month.

NSE master conventions used here
--------------------------------
    FinInstrmId   token                      TckrSymb   underlying (NIFTY / BANKNIFTY)
    FinInstrmNm   FUTIDX / OPTIDX            StockNm    trading symbol, e.g. NIFTY26D2220000CE
    XpryDt        expiry, seconds since 1980-01-01 (NSE epoch), 15:30 IST on expiry day
    StrkPric      strike in paise (x100)     OptnTp     CE / PE (blank or XX for futures)
    NewBrdLotQty  lot size                   BidIntrvl  tick size in paise
    DelFlg        Y = deleted contract

The auth token is read from $ERP_AUTH_TOKEN or the token file and is never printed.
"""

from __future__ import annotations

import base64
import csv
import gzip
import io
import json
import os
import time
from dataclasses import dataclass, asdict, fields
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Dict, Iterable, List, Optional
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

REPO_ROOT = Path(__file__).resolve().parents[2]
ERP_CONFIG = REPO_ROOT / "configs" / "erp.json"
NSE_EPOCH = datetime(1980, 1, 1)
RETRIES = 4


# --------------------------------------------------------------------------
# config and token
# --------------------------------------------------------------------------

def load_config(path: Path = ERP_CONFIG) -> dict:
    cfg = json.loads(path.read_text())
    for k in ("masters_dir", "contracts_dir", "token_file"):
        cfg[k] = str(Path(cfg[k]).expanduser())
    return cfg


def auth_token(cfg: dict) -> str:
    """Token from the env var, else the token file. Never printed or logged."""
    tok = os.environ.get(cfg["token_env"], "").strip()
    if not tok and Path(cfg["token_file"]).is_file():
        tok = Path(cfg["token_file"]).read_text().strip()
    if not tok:
        raise SystemExit(f"no ERP token: set ${cfg['token_env']} or write it to {cfg['token_file']}")
    return tok


# --------------------------------------------------------------------------
# download
# --------------------------------------------------------------------------

def _gzip_from_reply(raw: bytes) -> bytes:
    """The ERP replies with the gzip bytes directly, or JSON with the file base64-encoded inside."""
    if raw[:2] == b"\x1f\x8b":
        return raw
    try:
        env = json.loads(raw.decode("utf-8-sig"))
    except ValueError:
        raise ValueError(f"ERP reply is neither gzip nor JSON ({len(raw)} bytes)")
    status = str(env.get("status", "")).strip().lower()
    if status not in ("success", "ok", "200", "true"):
        raise FileNotFoundError(f"ERP: {env.get('message') or env.get('error') or 'download failed'}")

    def dig(v):
        if isinstance(v, str):
            s = v.split(",", 1)[1] if v.startswith("data:") else v
            return base64.b64decode("".join(s.split()), validate=True)
        if isinstance(v, list) and v and all(isinstance(i, int) for i in v):
            return bytes(v)
        if isinstance(v, dict):
            for k in ("file_content", "fileContent", "content", "base64", "file_data", "fileData", "file", "data"):
                if k in v:
                    try:
                        return dig(v[k])
                    except (ValueError, TypeError):
                        continue
        raise ValueError("ERP reply has no file content")

    out = dig(env.get("data", env))
    if out[:2] != b"\x1f\x8b":
        raise ValueError("ERP file content is not gzip")
    return out


def master_path(d: date, cfg: dict) -> Path:
    return Path(cfg["masters_dir"]) / cfg["filename_template"].format(date=d)


def download_master(d: date, cfg: dict, force: bool = False) -> Path:
    """Fetch the master dated `d` into masters_dir (skipped if already present). Raises FileNotFoundError if the ERP has none."""
    out = master_path(d, cfg)
    if out.is_file() and not force:
        return out
    body = json.dumps({"outer": cfg["outer"], "segment": cfg["segment"],
                       "path": cfg.get("path", ""), "filename": out.name}).encode()
    req = Request(cfg["url"], data=body, method="POST", headers={
        "Accept": "application/json", "Content-Type": "application/json",
        "auth-token": auth_token(cfg), "Cache-Control": "no-cache",
    })
    raw = None
    for attempt in range(1, RETRIES + 1):
        try:
            with urlopen(req, timeout=float(cfg.get("timeout_seconds", 30))) as r:  # noqa: S310 (internal service)
                raw = r.read()
            break
        except HTTPError as e:
            if e.code == 404:
                raise FileNotFoundError(f"ERP: {out.name} not found (404)")
            err = f"ERP HTTP {e.code} for {out.name}"
        except (URLError, TimeoutError) as e:
            err = f"ERP unreachable: {getattr(e, 'reason', e)}"
        if attempt < RETRIES:  # 5xx and timeouts are usually transient: wait and retry
            time.sleep(2 * attempt)
    if raw is None:
        raise RuntimeError(f"{err} (after {RETRIES} tries)")
    gz = _gzip_from_reply(raw)
    gzip.decompress(gz)[:1]  # fails loudly if the file is corrupt
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".part")
    tmp.write_bytes(gz)
    tmp.replace(out)  # only a complete file ever gets the final name
    return out


def download_range(start: date, end: date, cfg: dict) -> Dict[date, Path]:
    """Try every weekday from start to end; days with no master (holidays, future) are reported and skipped."""
    got = {}
    d = start
    while d <= end:
        if d.weekday() < 5:
            try:
                p = download_master(d, cfg)
                got[d] = p
                print(f"  {d}  {p.name}  {p.stat().st_size:,} B")
            except (FileNotFoundError, RuntimeError, ValueError) as e:
                print(f"  {d}  no master ({e})")
        d += timedelta(days=1)
    return got


def master_for_trade_date(trade_date: date, cfg: dict, download: bool = True) -> Path:
    """The master published `master_lag_days` before trade_date, or the most recent one before that."""
    d = trade_date - timedelta(days=int(cfg["master_lag_days"]))
    for _ in range(int(cfg["master_lookback_days"]) + 1):
        p = master_path(d, cfg)
        if p.is_file():
            return p
        if download and d.weekday() < 5:
            try:
                return download_master(d, cfg)
            except (FileNotFoundError, RuntimeError) as e:
                # the ERP answers 502/504 (not 404) for a file that does not exist, e.g. a holiday
                print(f"    note: {e}; trying the day before")
        d -= timedelta(days=1)
    raise FileNotFoundError(f"no contract master for trade date {trade_date}")


def inferred_holidays(start: date, end: date, cfg: dict) -> List[date]:
    """
    Weekdays in [start, end] with no master of their own although a later master exists.
    NSE publishes a master after every trading session, so such a day had no session.
    Call after downloading.
    """
    have = sorted(p for p in Path(cfg["masters_dir"]).glob("NSE_FO_contract_*.csv.gz") if not p.name.startswith("._"))
    dates = {datetime.strptime(p.name[16:24], "%d%m%Y").date() for p in have}
    if not dates:
        return []
    latest = max(dates)
    out, d = [], start
    while d <= min(end, latest):
        if d.weekday() < 5 and d not in dates:
            out.append(d)
        d += timedelta(days=1)
    return out


# --------------------------------------------------------------------------
# contract list
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Contract:
    trade_date: date
    underlying: str           # NIFTY / BANKNIFTY
    token: int                # FinInstrmId, the id used in the tick feed
    instrument: str           # FUTIDX / OPTIDX
    symbol: str               # trading symbol
    expiry: date
    strike: Optional[float]   # rupees; None for futures
    option_type: Optional[str]  # CE / PE; None for futures
    lot_size: int
    tick_size: float          # rupees
    master_file: str


def nse_seconds_to_date(v: str) -> date:
    return (NSE_EPOCH + timedelta(seconds=int(float(v)))).date()


def read_master(path: Path) -> Iterable[dict]:
    with gzip.open(path, "rt", encoding="utf-8-sig", newline="") as f:
        yield from csv.DictReader(f)


def build_contracts(trade_date: date, master: Path, symbols: List[str]) -> List[Contract]:
    """Every live future and option of `symbols` on trade_date: not deleted, expiry on or after trade_date."""
    wanted = {s.upper() for s in symbols}
    out = []
    for r in read_master(master):
        und = (r["TckrSymb"] or "").strip().upper()
        ins = (r["FinInstrmNm"] or "").strip().upper()
        if und not in wanted or ins not in ("FUTIDX", "OPTIDX"):
            continue
        if (r["DelFlg"] or "N").strip().upper() == "Y" or not r["XpryDt"]:
            continue
        expiry = nse_seconds_to_date(r["XpryDt"])
        if expiry < trade_date:
            continue
        is_opt = ins == "OPTIDX"
        opt = (r["OptnTp"] or "").strip().upper() if is_opt else None
        if is_opt and opt not in ("CE", "PE"):
            continue
        out.append(Contract(
            trade_date=trade_date, underlying=und, token=int(r["FinInstrmId"]), instrument=ins,
            symbol=r["StockNm"].strip(), expiry=expiry,
            strike=int(r["StrkPric"]) / 100 if is_opt else None, option_type=opt,
            lot_size=int(r["NewBrdLotQty"]), tick_size=int(r["BidIntrvl"]) / 100,
            master_file=master.name,
        ))
    out.sort(key=lambda c: (c.underlying, c.instrument, c.expiry, c.strike or 0, c.option_type or ""))
    return out


def write_contracts(contracts: List[Contract], path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    cols = [f.name for f in fields(Contract)]
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for c in contracts:
            w.writerow(asdict(c))
    return path


def summarize(contracts: List[Contract]) -> str:
    """One line per underlying and expiry: futures count, CE/PE counts, strike range, lot size."""
    groups: Dict[tuple, list] = {}
    for c in contracts:
        groups.setdefault((c.underlying, c.expiry), []).append(c)
    lines = []
    for (und, exp), cs in sorted(groups.items()):
        fut = sum(c.instrument == "FUTIDX" for c in cs)
        ce = [c for c in cs if c.option_type == "CE"]
        pe = [c for c in cs if c.option_type == "PE"]
        ks = sorted({c.strike for c in cs if c.strike is not None})
        rng = f"{ks[0]:.0f}-{ks[-1]:.0f}" if ks else "-"
        lots = ",".join(str(x) for x in sorted({c.lot_size for c in cs}))
        lines.append(f"    {und:<10} {exp}  fut {fut}  CE {len(ce):>4}  PE {len(pe):>4}  strikes {rng:<13} lot {lots}")
    return "\n".join(lines)


def trading_days(year: int, month: int, holidays: Iterable[date] = ()) -> List[date]:
    """Weekdays of the month, minus the given exchange holidays."""
    hol = set(holidays)
    d, out = date(year, month, 1), []
    while d.month == month:
        if d.weekday() < 5 and d not in hol:
            out.append(d)
        d += timedelta(days=1)
    return out
