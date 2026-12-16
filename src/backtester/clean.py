"""
Clean one trading day of raw NIFTY ticks into clean_v1/<day>/.

Input (read only, never modified):
    data_dir/nifty_option_ticks_<day>.csv
    data_dir/nifty_futures_<day>.csv
Output:
    clean_dir/<day>/options.parquet
    clean_dir/<day>/futures.parquet
    clean_dir/<day>/gaps.csv
    clean_dir/<day>/report.txt

Rules (agreed defaults, numbered as in the proposal)
    1. session      keep 09:15:00 <= timestamp <= 15:40:00
    2. types        timestamps, dates, floats and ints; empty cells -> NULL
    3. slim         options: drop the fut_* book repeated on every option row (it is in the futures file);
                    keep spot / spot_time
    4. duplicates   drop a row identical to the previous row of the same contract
                    (same LTP, trade, volume, OI and full 5-level book; spot is not compared)
    5. bad quotes   FLAG, never drop: crossed (bid1 > ask1), locked (bid1 = ask1), one_sided,
                    empty_book, bad_ltp (LTP null or <= 0)
    6. feed gaps    any stretch > GAP_SECONDS with no tick for any contract -> gaps.csv;
                    after_gap = 1 on each contract's first update after a gap
    7. derived      mid, spread, spread_pct (spread / mid * 100), only when both sides are present
    8. report       rows in / out per rule, flag counts, gaps, contracts without data

Uses DuckDB so a 4-5 GB CSV is processed in about a minute.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Dict, List, Optional

import duckdb

from .data import load_paths

CLEAN_VERSION = "clean_v1"
SESSION_START = "09:15:00"
SESSION_END = "15:40:00"
GAP_SECONDS = 2.0
LEVELS = 5


def clean_dir(day: str) -> Path:
    paths = load_paths()
    base = paths.get("clean_dir", paths["data_dir"].parent / CLEAN_VERSION)
    return Path(base) / day


# --------------------------------------------------------------------------
# column types for the raw CSVs (rule 2)
# --------------------------------------------------------------------------

def _book_cols(prefix: str = "") -> List[str]:
    out = []
    for i in range(1, LEVELS + 1):
        out += [f"{prefix}bid_{i}", f"{prefix}bid_qty_{i}", f"{prefix}ask_{i}", f"{prefix}ask_qty_{i}"]
    return out


def _types(header: List[str]) -> Dict[str, str]:
    t = {}
    for c in header:
        if c in ("timestamp", "spot_time", "last_trade_time"):
            t[c] = "TIMESTAMP"
        elif c == "expiry":
            t[c] = "DATE"
        elif c in ("symbol", "expiry_flag", "option_type", "moneyness"):
            t[c] = "VARCHAR"
        elif c in ("seq", "token", "volume", "oi", "total_buy_qty", "total_sell_qty", "last_trade_qty",
                   "atm_tie", "is_atm", "atm_distance_steps") or "qty" in c:
            t[c] = "BIGINT"
        else:
            t[c] = "DOUBLE"
    return t


def _read_csv_sql(path: Path) -> str:
    header = path.open().readline().strip().split(",")
    types = ", ".join(f"'{c}': '{v}'" for c, v in _types(header).items())
    return (f"read_csv('{path}', header=true, delim=',', quote='\"', "
            f"columns={{{types}}})")


# --------------------------------------------------------------------------
# cleaning steps (SQL on one table)
# --------------------------------------------------------------------------

def _clean_table(con, src_sql: str, name: str, day: str, drop_cols: List[str], gaps_table: str) -> Dict[str, int]:
    """Build table `name` from the raw CSV; returns row counts per rule."""
    d = f"{day[:4]}-{day[4:6]}-{day[6:]}"
    counts = {}

    # raw, with a stable row number (file order) for tie-breaking
    con.execute(f"CREATE OR REPLACE TEMP TABLE {name}_raw AS "
                f"SELECT row_number() OVER () AS raw_row, * FROM {src_sql}")
    counts["rows_in"] = con.execute(f"SELECT count(*) FROM {name}_raw").fetchone()[0]

    # 1. session filter
    con.execute(f"""CREATE OR REPLACE TEMP TABLE {name}_s AS SELECT * FROM {name}_raw
        WHERE timestamp >= TIMESTAMP '{d} {SESSION_START}' AND timestamp <= TIMESTAMP '{d} {SESSION_END}'""")
    n_s = con.execute(f"SELECT count(*) FROM {name}_s").fetchone()[0]
    counts["removed_outside_session"] = counts["rows_in"] - n_s

    # 4. duplicates: same content as the previous row of the same token
    cols = [r[0] for r in con.execute(f"DESCRIBE {name}_s").fetchall()]
    key = [c for c in ["ltp", "last_trade_qty", "last_trade_time", "avg_trade_price", "volume", "oi",
                       "total_buy_qty", "total_sell_qty"] + _book_cols() if c in cols]
    key_expr = "hash(" + ", ".join(key) + ")"
    con.execute(f"""CREATE OR REPLACE TEMP TABLE {name}_d AS
        SELECT * EXCLUDE (k, prev_k) FROM (
            SELECT *, {key_expr} AS k,
                   lag({key_expr}) OVER (PARTITION BY token ORDER BY timestamp, raw_row) AS prev_k
            FROM {name}_s)
        WHERE prev_k IS NULL OR k <> prev_k""")
    n_d = con.execute(f"SELECT count(*) FROM {name}_d").fetchone()[0]
    counts["removed_duplicates"] = n_s - n_d

    # 3. slim + 5. flags + 6. after_gap + 7. derived
    keep = [c for c in cols if c not in drop_cols]
    con.execute(f"""CREATE OR REPLACE TEMP TABLE {name}_f AS
        SELECT {', '.join(keep)},
            lag(timestamp) OVER (PARTITION BY token ORDER BY timestamp, raw_row) AS prev_ts
        FROM {name}_d""")
    has_bid = "(bid_1 > 0 AND bid_qty_1 > 0)"
    has_ask = "(ask_1 > 0 AND ask_qty_1 > 0)"
    con.execute(f"""CREATE OR REPLACE TABLE {name} AS
        SELECT f.* EXCLUDE (prev_ts),
            CAST({has_bid} AND {has_ask} AND bid_1 > ask_1 AS TINYINT)          AS flag_crossed,
            CAST({has_bid} AND {has_ask} AND bid_1 = ask_1 AS TINYINT)          AS flag_locked,
            CAST(({has_bid}) <> ({has_ask}) AS TINYINT)                         AS flag_one_sided,
            CAST(NOT {has_bid} AND NOT {has_ask} AS TINYINT)                    AS flag_empty_book,
            CAST(ltp IS NULL OR ltp <= 0 AS TINYINT)                            AS flag_bad_ltp,
            CAST(g.gap_end IS NOT NULL AND (f.prev_ts IS NULL OR f.prev_ts < g.gap_end)
                 AND g.gap_end > TIMESTAMP '{d} {SESSION_START}' AS TINYINT)    AS after_gap,
            CASE WHEN {has_bid} AND {has_ask} THEN (bid_1 + ask_1) / 2 END      AS mid,
            CASE WHEN {has_bid} AND {has_ask} THEN ask_1 - bid_1 END            AS spread,
            CASE WHEN {has_bid} AND {has_ask} THEN (ask_1 - bid_1) / ((bid_1 + ask_1) / 2) * 100 END AS spread_pct
        FROM {name}_f f
        ASOF LEFT JOIN {gaps_table} g ON f.timestamp >= g.gap_end
        ORDER BY f.timestamp, f.raw_row""")
    counts["rows_out"] = con.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
    for flag in ("flag_crossed", "flag_locked", "flag_one_sided", "flag_empty_book", "flag_bad_ltp", "after_gap"):
        counts[flag] = con.execute(f"SELECT sum({flag}) FROM {name}").fetchone()[0] or 0
    return counts


def _find_gaps(con, src_sqls: List[str], day: str) -> None:
    """6. gaps: consecutive in-session ticks (options and futures together) more than GAP_SECONDS apart."""
    d = f"{day[:4]}-{day[4:6]}-{day[6:]}"
    union = " UNION ALL ".join(f"SELECT timestamp FROM {s}" for s in src_sqls)
    con.execute(f"""CREATE OR REPLACE TEMP TABLE gaps AS
        SELECT prev AS gap_start, timestamp AS gap_end,
               epoch_ms(timestamp) / 1000.0 - epoch_ms(prev) / 1000.0 AS duration_s
        FROM (SELECT timestamp, lag(timestamp) OVER (ORDER BY timestamp) AS prev FROM ({union})
              WHERE timestamp >= TIMESTAMP '{d} {SESSION_START}' AND timestamp <= TIMESTAMP '{d} {SESSION_END}')
        WHERE prev IS NOT NULL AND timestamp - prev > to_milliseconds({int(GAP_SECONDS * 1000)})
        ORDER BY gap_start""")


# --------------------------------------------------------------------------
# one day
# --------------------------------------------------------------------------

def clean_day(day: str, contracts_csv: Optional[Path] = None, threads: int = 8) -> Path:
    paths = load_paths()
    data_dir = paths["data_dir"]
    opt_csv = data_dir / f"nifty_option_ticks_{day}.csv"
    fut_csv = data_dir / f"nifty_futures_{day}.csv"
    out = clean_dir(day)
    if out.exists() and any(out.iterdir()):
        raise SystemExit(f"{out} already exists: {CLEAN_VERSION} is never overwritten (delete it yourself or bump the version)")
    tmp = out.with_name(out.name + ".part")
    tmp.mkdir(parents=True, exist_ok=True)

    t0 = time.time()
    con = duckdb.connect()
    con.execute(f"SET threads = {threads}")
    con.execute("SET preserve_insertion_order = true")
    opt_src, fut_src = _read_csv_sql(opt_csv), _read_csv_sql(fut_csv)

    # materialize the raw files once (they are read twice: gaps and cleaning)
    con.execute(f"CREATE TEMP TABLE opt_src AS SELECT * FROM {opt_src}")
    con.execute(f"CREATE TEMP TABLE fut_src AS SELECT * FROM {fut_src}")
    _find_gaps(con, ["opt_src", "fut_src"], day)

    fut_drop = []
    opt_drop = [c for c in _book_cols("fut_")]
    opt = _clean_table(con, "opt_src", "options", day, opt_drop, "gaps")
    fut = _clean_table(con, "fut_src", "futures", day, fut_drop, "gaps")

    con.execute(f"COPY options TO '{tmp / 'options.parquet'}' (FORMAT parquet, COMPRESSION zstd)")
    con.execute(f"COPY futures TO '{tmp / 'futures.parquet'}' (FORMAT parquet, COMPRESSION zstd)")
    con.execute(f"COPY gaps TO '{tmp / 'gaps.csv'}' (HEADER, DELIMITER ',')")

    # 8. report
    gaps = con.execute("SELECT count(*), coalesce(sum(duration_s),0), coalesce(max(duration_s),0) FROM gaps").fetchone()
    first_last = con.execute("SELECT min(timestamp), max(timestamp), count(DISTINCT token) FROM options").fetchone()
    missing = []
    if contracts_csv and Path(contracts_csv).is_file():
        con.execute(f"CREATE TEMP TABLE tok AS SELECT * FROM read_csv('{contracts_csv}', header=true)")
        missing = [r[0] for r in con.execute(
            "SELECT symbol FROM tok WHERE token NOT IN (SELECT token FROM options) "
            "AND token NOT IN (SELECT token FROM futures) ORDER BY symbol").fetchall()]

    lines = [f"{CLEAN_VERSION}  day {day}  built {time.strftime('%Y-%m-%d %H:%M:%S')}  ({time.time() - t0:.0f} s)",
             f"inputs: {opt_csv.name} ({opt_csv.stat().st_size / 1e9:.2f} GB), {fut_csv.name} ({fut_csv.stat().st_size / 1e6:.1f} MB)",
             f"session {SESSION_START}-{SESSION_END}, gap threshold {GAP_SECONDS} s", ""]
    for label, c in (("OPTIONS", opt), ("FUTURES", fut)):
        lines.append(label)
        for k in ("rows_in", "removed_outside_session", "removed_duplicates", "rows_out"):
            lines.append(f"  {k:<26}{c[k]:>12,}")
        lines.append("  flags (rows kept, marked):")
        for k in ("flag_crossed", "flag_locked", "flag_one_sided", "flag_empty_book", "flag_bad_ltp", "after_gap"):
            lines.append(f"    {k:<24}{c[k]:>12,}  ({c[k] / max(c['rows_out'], 1) * 100:.2f}%)")
        lines.append("")
    lines.append(f"GAPS > {GAP_SECONDS} s: {gaps[0]}  total {gaps[1]:.1f} s  longest {gaps[2]:.1f} s  (see gaps.csv)")
    lines.append(f"options span {first_last[0]} -> {first_last[1]}, {first_last[2]} contracts with ticks")
    if contracts_csv:
        lines.append(f"contracts in {Path(contracts_csv).name} with no ticks: {len(missing)}"
                     + (f" (e.g. {', '.join(missing[:5])})" if missing else ""))
    (tmp / "report.txt").write_text("\n".join(lines) + "\n")
    con.close()

    if out.exists():
        out.rmdir()  # empty
    tmp.rename(out)
    return out
