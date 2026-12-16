"""
Feature engineering and target for one day, on a 1-second grid (features_v1).

Input : clean_v1/<day>/futures.parquet, clean_v1/<day>/options.parquet
Output: features_v1/<day>/features.parquet  (one row per second)
        features_v1/<day>/report.txt

Conventions
-----------
* Grid: t = 09:15:01, 09:15:02, ... 15:29:59. The row for t holds the state of the
  market as of t: the last tick with timestamp < t (ticks inside (t-1, t] belong to t).
  Every feature at t uses only ticks up to t. Nothing from the future.
* "fut" is the current-month NIFTY future (DEC, nearest FUTIDX expiry); "jan" the next one.
* Options features use the nearest option expiry of the day.
* Returns are in basis points (1 bp = 0.01%).
* There is no NIFTY index (spot) series in the data: the raw "spot" column is the DEC
  futures LTP. The underlying used for ATM is the put-call-parity forward of the nearest expiry.

Target (horizon H = 60 s)
-------------------------
    target_ret_60s  = (fut_mid[t+60] / fut_mid[t] - 1) * 1e4        regression target, bp
    target_dir_60s  = +1 if target_ret_60s >  DEAD_BAND_BP
                      -1 if target_ret_60s < -DEAD_BAND_BP
                       0 otherwise                                   classification target
The last 60 rows have no target (NaN).

Split (single day, time-ordered, no shuffling)
----------------------------------------------
    train: t + 60 s <= 13:30:00  (its target window ends before the test period)
    test : t >= 13:30:00
    gap  : the 60 rows in between are left out of both
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict

import duckdb
import numpy as np
import pandas as pd

from .clean import clean_dir
from .data import load_paths

FEATURES_VERSION = "features_v1"
HORIZON_S = 60
DEAD_BAND_BP = 2.0                 # 0.02 %
GRID_START, GRID_END = "09:15:01", "15:29:59"
SPLIT_AT = "13:30:00"
CLOSE = "15:30:00"
RET_WINDOWS = (1, 5, 15, 60, 300)  # seconds
VOL_WINDOWS = (60, 300)
FLOW_WINDOWS = (5, 15, 60)
ATM_BAND = 5                       # strikes each side of ATM for OI-change features


def features_dir(day: str) -> Path:
    paths = load_paths()
    return Path(paths.get("features_dir", paths["data_dir"].parent / FEATURES_VERSION)) / day


def _grid(day: str) -> pd.DatetimeIndex:
    d = f"{day[:4]}-{day[4:6]}-{day[6:]}"
    return pd.date_range(f"{d} {GRID_START}", f"{d} {GRID_END}", freq="1s")


def _bp(a, b):
    return (a / b - 1.0) * 1e4


# --------------------------------------------------------------------------
# futures: per-second state + trade flow
# --------------------------------------------------------------------------

def _futures_per_second(con, path: Path) -> Dict[int, pd.DataFrame]:
    """For each futures token: last book state in each second, plus per-second trade flow."""
    df = con.execute(f"""
        WITH t AS (
            SELECT *,
                   volume - lag(volume) OVER w                       AS dvol,
                   lag(bid_1) OVER w AS pbid, lag(ask_1) OVER w AS pask
            FROM '{path}'
            WINDOW w AS (PARTITION BY token ORDER BY timestamp, raw_row)
        ), s AS (
            SELECT *,
                   -- trade sign (tick rule against the previous quote): +1 buyer-initiated, -1 seller-initiated
                   CASE WHEN dvol > 0 AND ltp >= pask THEN 1
                        WHEN dvol > 0 AND ltp <= pbid THEN -1
                        WHEN dvol > 0 THEN sign(ltp - (pbid + pask) / 2)
                        ELSE 0 END                                   AS tsign,
                   date_trunc('second', timestamp) + INTERVAL 1 SECOND AS sec
            FROM t
        )
        SELECT token, sec,
               arg_max(mid, (timestamp, raw_row))       AS mid,
               arg_max(spread, (timestamp, raw_row))    AS spread,
               arg_max(ltp, (timestamp, raw_row))       AS ltp,
               arg_max(avg_trade_price, (timestamp, raw_row)) AS atp,
               arg_max(volume, (timestamp, raw_row))    AS volume,
               arg_max(oi, (timestamp, raw_row))        AS oi,
               arg_max(bid_1, (timestamp, raw_row)) AS bid_1, arg_max(ask_1, (timestamp, raw_row)) AS ask_1,
               arg_max(bid_qty_1, (timestamp, raw_row)) AS bq1, arg_max(ask_qty_1, (timestamp, raw_row)) AS aq1,
               arg_max(bid_qty_1 + bid_qty_2 + bid_qty_3 + bid_qty_4 + bid_qty_5, (timestamp, raw_row)) AS bq5,
               arg_max(ask_qty_1 + ask_qty_2 + ask_qty_3 + ask_qty_4 + ask_qty_5, (timestamp, raw_row)) AS aq5,
               sum(greatest(coalesce(dvol, 0), 0))      AS vol_s,
               sum(greatest(coalesce(dvol, 0), 0) * tsign) AS svol_s,
               sum(CASE WHEN dvol > 0 THEN 1 ELSE 0 END) AS ntrades_s,
               min(expiry)                              AS expiry
        FROM s GROUP BY token, sec ORDER BY token, sec
    """).df()
    return {tok: g.drop(columns="token").set_index("sec") for tok, g in df.groupby("token")}


def _on_grid(g: pd.DataFrame, grid: pd.DatetimeIndex, flow_cols=("vol_s", "svol_s", "ntrades_s")) -> pd.DataFrame:
    """State columns forward-filled onto the grid; flow columns summed per second (0 when no trade)."""
    g = g[g.index <= grid[-1]]
    state = g.drop(columns=list(flow_cols)).reindex(grid.union(g.index)).ffill().reindex(grid)
    flow = g[list(flow_cols)].groupby(np.maximum(g.index, grid[0])).sum().reindex(grid, fill_value=0)
    return state.join(flow)


def futures_features(fut: pd.DataFrame, jan: pd.DataFrame) -> pd.DataFrame:
    f = pd.DataFrame(index=fut.index)
    mid = fut["mid"]
    f["fut_mid"] = mid
    r1 = np.log(mid).diff() * 1e4
    # C1 price
    for w in RET_WINDOWS:
        f[f"fut_ret_{w}s"] = _bp(mid, mid.shift(w))
    for w in VOL_WINDOWS:
        f[f"fut_vol_{w}s"] = r1.rolling(w, min_periods=w // 2).std()
    day_open = mid.dropna().iloc[0]
    f["fut_from_open_bp"] = _bp(mid, day_open)
    f["fut_from_high_bp"] = _bp(mid, mid.cummax())
    f["fut_from_low_bp"] = _bp(mid, mid.cummin())
    f["fut_vwap_gap_bp"] = _bp(mid, fut["atp"])
    # C2 book
    f["fut_spread_bp"] = fut["spread"] / mid * 1e4
    f["fut_imb_1"] = (fut["bq1"] - fut["aq1"]) / (fut["bq1"] + fut["aq1"])
    f["fut_imb_5"] = (fut["bq5"] - fut["aq5"]) / (fut["bq5"] + fut["aq5"])
    micro = (fut["bid_1"] * fut["aq1"] + fut["ask_1"] * fut["bq1"]) / (fut["bq1"] + fut["aq1"])
    f["fut_micro_gap_bp"] = _bp(micro, mid)
    f["fut_bid_depth_chg_5s"] = fut["bq5"].pct_change(5, fill_method=None)
    f["fut_ask_depth_chg_5s"] = fut["aq5"].pct_change(5, fill_method=None)
    # C3 trade flow
    for w in FLOW_WINDOWS:
        v = fut["vol_s"].rolling(w, min_periods=1).sum()
        sv = fut["svol_s"].rolling(w, min_periods=1).sum()
        f[f"fut_volume_{w}s"] = v
        f[f"fut_signed_vol_ratio_{w}s"] = (sv / v).where(v > 0, 0.0)
        f[f"fut_ntrades_{w}s"] = fut["ntrades_s"].rolling(w, min_periods=1).sum()
    f["fut_oi_chg_60s"] = fut["oi"].diff(60)
    # C4 calendar spread (basis to spot is added with the options, where spot lives)
    f["cal_spread"] = jan["mid"] - mid
    f["cal_spread_chg_60s"] = f["cal_spread"].diff(60)
    return f


# --------------------------------------------------------------------------
# options: per-second chain for the nearest expiry
# --------------------------------------------------------------------------

def options_features(con, path: Path, grid: pd.DatetimeIndex, fut_mid: pd.Series):
    near = con.execute(f"SELECT min(expiry) FROM '{path}'").fetchone()[0]
    per_s = con.execute(f"""
        SELECT token, any_value(strike) AS strike, any_value(option_type) AS cp,
               date_trunc('second', timestamp) + INTERVAL 1 SECOND AS sec,
               arg_max(mid, (timestamp, raw_row))    AS mid,
               arg_max(oi, (timestamp, raw_row))     AS oi,
               arg_max(volume, (timestamp, raw_row)) AS volume
        FROM '{path}' WHERE expiry = DATE '{near}'
        GROUP BY token, sec
    """).df()
    # NOTE: the raw "spot" column is NOT the NIFTY index: it equals the DEC futures LTP on every row
    # (checked on 20261202), and the raw feed has no index ticks. So it is not used. The underlying
    # is the synthetic forward of the nearest expiry from put-call parity: F = K + C - P.

    strikes = np.array(sorted(per_s["strike"].unique()))
    # wide matrices [second, strike] for CE and PE, forward-filled in time
    def wide(col, cp):
        w = per_s[per_s.cp == cp].pivot_table(index="sec", columns="strike", values=col, aggfunc="last")
        w = w.reindex(columns=strikes)
        return w.reindex(grid.union(w.index)).ffill().reindex(grid)
    ce_mid, pe_mid = wide("mid", "CE").to_numpy(), wide("mid", "PE").to_numpy()
    ce_oi, pe_oi = wide("oi", "CE").to_numpy(), wide("oi", "PE").to_numpy()
    ce_vol, pe_vol = wide("volume", "CE").to_numpy(), wide("volume", "PE").to_numpy()

    o = pd.DataFrame(index=grid)
    rows = np.arange(len(grid))

    # Synthetic underlying: start from the futures mid, take the nearest strike K, compute
    # F = K + C(K) - P(K) (no discounting: < 1 week to expiry), re-pick K nearest F, repeat.
    guess = fut_mid.to_numpy().astype(float)
    ok = ~np.isnan(guess)
    safe = np.zeros(len(grid), dtype=int)
    for _ in range(3):
        safe[ok] = np.abs(strikes[None, :] - guess[ok, None]).argmin(axis=1)
        fwd = strikes[safe] + ce_mid[rows, safe] - pe_mid[rows, safe]
        good = ok & ~np.isnan(fwd)
        guess = np.where(good, fwd, guess)
    c_atm, p_atm = ce_mid[rows, safe], pe_mid[rows, safe]
    ok = ok & ~np.isnan(c_atm) & ~np.isnan(p_atm)
    c_atm[~ok], p_atm[~ok] = np.nan, np.nan

    o["underlying_fwd"] = np.where(ok, strikes[safe] + c_atm - p_atm, np.nan)
    o["underlying_ret_60s"] = _bp(o["underlying_fwd"], o["underlying_fwd"].shift(60))
    o["atm_strike"] = np.where(ok, strikes[safe], np.nan)
    o["atm_straddle"] = c_atm + p_atm
    o["atm_straddle_ret_60s"] = _bp(o["atm_straddle"], o["atm_straddle"].shift(60))
    o["atm_straddle_pct"] = o["atm_straddle"] / o["underlying_fwd"] * 100
    o["call_put_skew_atm_bp"] = (c_atm - p_atm) / o["underlying_fwd"] * 1e4
    # C4 basis: DEC future vs the synthetic near-expiry forward
    o["basis"] = fut_mid.to_numpy() - o["underlying_fwd"]
    o["basis_chg_60s"] = o["basis"].diff(60)
    # positioning across the whole near-expiry chain
    o["pcr_oi"] = np.nansum(pe_oi, axis=1) / np.nansum(ce_oi, axis=1)
    o["pcr_volume"] = np.nansum(pe_vol, axis=1) / np.nansum(ce_vol, axis=1)
    o["pcr_oi_chg_60s"] = o["pcr_oi"].diff(60)
    # OI change over 60 s in the strikes ATM-5 .. ATM+5 (the strikes of now, compared with 60 s ago)
    offs = np.arange(-ATM_BAND, ATM_BAND + 1)
    idx = np.clip(safe[:, None] + offs[None, :], 0, len(strikes) - 1)
    lag = np.clip(rows - 60, 0, None)
    for name, m in (("ce", ce_oi), ("pe", pe_oi)):
        now = np.nansum(m[rows[:, None], idx], axis=1)
        before = np.nansum(m[lag[:, None], idx], axis=1)
        chg = now - before
        chg[rows < 60] = np.nan
        chg[~ok] = np.nan
        o[f"{name}_oi_chg_atm_band_60s"] = chg
    o["oi_chg_put_minus_call_60s"] = o["pe_oi_chg_atm_band_60s"] - o["ce_oi_chg_atm_band_60s"]
    return o, near


# --------------------------------------------------------------------------
# one day
# --------------------------------------------------------------------------

def build_day(day: str, threads: int = 8) -> Path:
    t0 = time.time()
    src = clean_dir(day)
    out = features_dir(day)
    if out.exists() and any(out.iterdir()):
        raise SystemExit(f"{out} already exists: {FEATURES_VERSION} is never overwritten")
    con = duckdb.connect()
    con.execute(f"SET threads = {threads}")
    grid = _grid(day)

    futs = _futures_per_second(con, src / "futures.parquet")
    by_expiry = sorted(futs, key=lambda tok: futs[tok]["expiry"].dropna().iloc[0])
    fut = _on_grid(futs[by_expiry[0]], grid)
    jan = _on_grid(futs[by_expiry[1]], grid)
    F = futures_features(fut, jan)
    O, near_expiry = options_features(con, src / "options.parquet", grid, F["fut_mid"])
    X = F.join(O)

    # C8 time
    d = grid[0].normalize()
    close = pd.Timestamp(f"{d.date()} {CLOSE}")
    X["secs_since_open"] = (grid - pd.Timestamp(f"{d.date()} 09:15:00")).total_seconds()
    X["secs_to_close"] = (close - grid).total_seconds()
    expiry_close = pd.Timestamp(f"{near_expiry} {CLOSE}")
    X["days_to_expiry"] = (expiry_close - grid).total_seconds() / 86400

    # target
    mid = X["fut_mid"]
    X["target_ret_60s"] = _bp(mid.shift(-HORIZON_S), mid)
    X["target_dir_60s"] = np.select([X["target_ret_60s"] > DEAD_BAND_BP, X["target_ret_60s"] < -DEAD_BAND_BP],
                                    [1, -1], 0).astype(float)
    X.loc[X["target_ret_60s"].isna(), "target_dir_60s"] = np.nan

    # split
    split_at = pd.Timestamp(f"{d.date()} {SPLIT_AT}")
    X["split"] = np.where(grid + pd.Timedelta(seconds=HORIZON_S) <= split_at, "train",
                          np.where(grid >= split_at, "test", "gap"))
    X.loc[X["target_ret_60s"].isna(), "split"] = "none"
    X.index.name = "ts"

    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".part")
    tmp.mkdir(exist_ok=True)
    X.reset_index().to_parquet(tmp / "features.parquet", index=False)
    (tmp / "report.txt").write_text(report(X, day, near_expiry, time.time() - t0))
    tmp.rename(out)
    return out


def report(X: pd.DataFrame, day: str, near_expiry, secs: float) -> str:
    feat = [c for c in X.columns if not c.startswith("target_") and c not in ("split",)]
    L = [f"{FEATURES_VERSION}  day {day}  rows {len(X):,}  features {len(feat)}  ({secs:.0f} s)",
         f"grid {GRID_START}-{GRID_END} every 1 s; options = nearest expiry {near_expiry}",
         f"target: futures mid return {HORIZON_S} s ahead (bp); direction with dead band +/-{DEAD_BAND_BP} bp", ""]
    L.append("SPLIT          rows    up   flat   down   mean ret bp   std bp")
    for s in ("train", "gap", "test", "none"):
        x = X[X.split == s]
        if s == "none" or len(x) == 0:
            L.append(f"  {s:<8}{len(x):>8,}")
            continue
        vc = x["target_dir_60s"].value_counts(normalize=True)
        L.append(f"  {s:<8}{len(x):>8,}  {vc.get(1, 0):5.1%} {vc.get(0, 0):5.1%} {vc.get(-1, 0):5.1%}"
                 f"   {x['target_ret_60s'].mean():10.2f}   {x['target_ret_60s'].std():6.2f}")
    L.append("")
    tr = X[X.split == "train"]
    L.append("FEATURE                         missing  train corr w/ target_ret (Spearman)")
    corr = tr[feat].rank().corrwith(tr["target_ret_60s"].rank())  # Spearman = Pearson on ranks
    for c in feat:
        miss = X[c].isna().mean()
        L.append(f"  {c:<30}{miss:7.1%}   {corr.get(c, np.nan):+.3f}")
    return "\n".join(L) + "\n"
