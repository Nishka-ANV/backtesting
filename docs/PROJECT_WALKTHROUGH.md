# NIFTY Backtester: what has been done so far, step by step

This document explains, in plain language, everything built so far: what each step does, **why** it was
done, what we found in the data along the way, and **which file** does it. It is written so that someone
who has not seen the code can follow it.

Status as of 16 Dec 2026. Steps 1–8 below are done. Nothing beyond the feature table (step 8) has been
built yet. The plan for what comes next is at the end.

---

## Contents

1. [The big picture](#1-the-big-picture)
2. [Where everything lives](#2-where-everything-lives)
3. [Step 1: Looking at the raw data (first survey)](#3-step-1-looking-at-the-raw-data-first-survey)
4. [Step 2: Setting up the project](#4-step-2-setting-up-the-project)
5. [Step 3: The raw data loader](#5-step-3-the-raw-data-loader)
6. [Step 4: Downloading contract masters from the ERP](#6-step-4-downloading-contract-masters-from-the-erp)
7. [Step 5: Building the contract lists (NIFTY + BANKNIFTY)](#7-step-5-building-the-contract-lists-nifty--banknifty)
8. [Step 6: Cleaning the data](#8-step-6-cleaning-the-data)
9. [Step 7: What we learned about the data (EDA findings)](#9-step-7-what-we-learned-about-the-data-eda-findings)
10. [Step 8: Feature engineering and the target](#10-step-8-feature-engineering-and-the-target)
11. [Decisions taken and who took them](#11-decisions-taken-and-who-took-them)
12. [Known limitations](#12-known-limitations)
13. [What comes next](#13-what-comes-next)
14. [Glossary](#14-glossary)
15. [Commit history](#15-commit-history)

---

## 1. The big picture

**Goal:** build a backtester for NIFTY options from scratch. A backtester replays real past market data
and asks "if I had traded this way on that day, what would have happened?"

To get there, we need, in order:

1. **Know what we have:** look at the recorded market data.
2. **Know what can be traded:** the list of every contract (futures and options) that existed on each day,
   with its expiry, strike, lot size and the numeric "token" the data uses to identify it.
3. **Clean data:** remove junk, mark suspicious rows, record gaps in the recording.
4. **Features and a target:** turn millions of raw ticks into a neat table, one row per second, with
   numbers that describe the market at that moment (features) and what happened next (the target).
5. *(next)* Models and trading rules, then a simulator that tests them with realistic prices and costs.

Rules we followed throughout:

- **The raw data is never changed.** Every step only reads it and writes its results to a new folder.
- **Outputs are versioned** (`clean_v1`, `features_v1`). If the rules change, we write `clean_v2`
  instead of overwriting, so old results can always be compared.
- **Nothing from the future leaks into the past.** A feature at 10:00:00 only uses data up to 10:00:00.
- **Everything is built from scratch.** Older pipeline code on the same machine (`/Volumes/MySSD/spike/...`)
  was not reused. The only thing taken from it was the ERP server's address and request format (step 4),
  which is configuration, not logic.

---

## 2. Where everything lives

Everything runs on the Mac (`yashnmehta@192.168.119.206`), on the external SSD.

| What | Where |
|---|---|
| Code (git repository) | `/Volumes/MySSD/nishka/backtester` → GitHub `Nishka-ANV/backtesting` |
| Raw data (read only) | `/Volumes/MySSD/nishka/data` |
| Contract masters downloaded from the ERP | `/Volumes/MySSD/nishka/masters` |
| Contract lists we built | `/Volumes/MySSD/nishka/contracts/YYYYMM/` |
| Cleaned data | `/Volumes/MySSD/nishka/clean_v1/YYYYMMDD/` |
| Feature tables | `/Volumes/MySSD/nishka/features_v1/YYYYMMDD/` |
| (future) Backtest results | `/Volumes/MySSD/nishka/results` |
| Python environment | `~/.venvs/backtester` (on the Mac's internal disk) |

Code files inside the repository:

| File | What it does |
|---|---|
| `configs/paths.yaml` | Where the raw data and results folders are |
| `configs/erp.json` | ERP server address, where to save masters and contract lists (no password/token inside) |
| `configs/nse_holidays.txt` | Exchange holidays confirmed by you (10 and 24 Nov 2026) |
| `src/backtester/data.py` | Raw data loader (step 3) |
| `src/backtester/contracts.py` | ERP download + contract lists (steps 4–5) |
| `src/backtester/clean.py` | Cleaning (step 6) |
| `src/backtester/features.py` | Features and target (step 8) |
| `scripts/show_chain.py` | Prints the option chain at a chosen time (uses `data.py`) |
| `scripts/build_contracts.py` | Runs steps 4–5 for a month |
| `scripts/clean_day.py` | Runs step 6 for a day or all days |
| `scripts/build_features.py` | Runs step 8 for a day |
| `requirements.txt` | Python packages used |
| `README.md` | Short how-to |

To run anything:

```bash
source ~/.venvs/backtester/bin/activate
cd /Volumes/MySSD/nishka/backtester
python scripts/<script>.py ...
```

---

## 3. Step 1: Looking at the raw data (first survey)

**Why:** before writing any code you need to know what files exist, how big they are, what is inside,
what dates they cover and how contracts are identified. Otherwise you design for data you don't have.

**How:** connected to the Mac over SSH and only *listed and read* files (no changes).

### What is in `/Volumes/MySSD/nishka/data`

- **6 trading days:** 2, 3, 4, 7, 9 and 10 Dec 2026. 8 Dec (an expiry day) has no tick data.
- **NIFTY only.** There is no BANKNIFTY tick data anywhere on the SSD.
- For each day `D` there are these raw files:

| File | Size | What it is |
|---|---|---|
| `nifty_option_ticks_D.csv` | 3.8–4.6 GB | Every update of every NIFTY option's price and order book that day (~9–11 million rows) |
| `nifty_futures_D.csv` | ~17–18 MB | Every update of the two NIFTY futures (DEC and JAN) (~60,000 rows) |
| `nifty_feed_D.csv` | 2.4–2.9 GB | The same updates in the exchange's raw broadcast format (identified only by number) |
| `nifty_D_tokens.csv` | ~65 KB | The list of contracts that were recorded that day |
| `pipeline_D.log` | small | Log of the old pipeline that produced these files |

- There were also older processed folders (`clean/`, `parquet/`, `features/`) made by the old pipeline.
  **We do not use them**; we build our own.

### What one row looks like

**Option tick** (`nifty_option_ticks_D.csv`), 64 columns. The main ones:

- `timestamp`: when the update arrived, to the millisecond (e.g. `2026-12-02 09:15:00.499`)
- `token`: the exchange's numeric id of the contract (e.g. `42845`)
- `symbol`: readable name, e.g. `NIFTY26D0827050CE` = NIFTY, 2026, December, 08 (day), strike 27050, Call
- `expiry`, `strike`, `option_type` (CE = call, PE = put), `expiry_flag` (CURRENT_WEEK / NEXT_WEEK)
- `ltp` (last traded price), `last_trade_qty`, `last_trade_time`, `volume` (total traded today), `oi` (open interest)
- `bid_1..5`, `bid_qty_1..5`, `ask_1..5`, `ask_qty_1..5`: the top 5 buy and sell prices and quantities
- `spot`, `spot_time`, and the futures' 5-level book (`fut_bid_1...`) copied onto every option row
- some columns the old pipeline computed: `atm_strike`, `is_atm`, `moneyness`, etc.

**Futures tick** (`nifty_futures_D.csv`): same idea for the two futures, plus day open/high/low/previous close.

**Tokens file** (`nifty_D_tokens.csv`): `token, instrument, symbol, underlying, expiry, strike, option_type, lot_size, leg`.
For example, on 2 Dec: DEC future (expiry 29 Dec), JAN future (25 Jan), 516 options expiring 8 Dec and 466 expiring 15 Dec.
Lot size is 65 for everything.

### First findings

- No separate "contract master" in the data folder; the tokens file was the only contract list.
- November 2026 and the 1 Dec 2026 expiry are **not** in the tick data.
- The old pipeline's log showed the files were cut out of a much bigger daily file
  (`NSE_FO_YYYYMMDD.csv`, ~59 GB, all F&O instruments) on another mount of the Mac.

---

## 4. Step 2: Setting up the project

**Why:** we needed a place for the code that is versioned (git), backed up (GitHub), and a Python
environment with the right tools.

What was done and why:

- **Repository** at `/Volumes/MySSD/nishka/backtester` (your choice: on the SSD). Linked to GitHub
  `Nishka-ANV/backtesting`. Commits are signed as `nishka-anv`.
- **The SSD is formatted exFAT** (a Windows/Mac-compatible format). exFAT doesn't support file permissions
  or symbolic links, and macOS writes hidden `._filename` files next to everything. So:
  - git was told to ignore file permissions and symlinks for this repository;
  - `.gitignore` excludes the `._*` files, `.DS_Store`, Python caches, and **all data files**
    (`*.csv`, `*.parquet`, `*.log`, `data/`, `results/`), so data can never be pushed to GitHub by accident.
- **Python environment** at `~/.venvs/backtester` on the Mac's *internal* disk, because a Python
  environment needs symbolic links, which exFAT can't hold.
  - Installed with `uv` (a fast Python installer) into `~/.local/bin`.
  - Python 3.12 with `pandas` (tables), `numpy` (maths), `pyarrow` (Parquet files), `duckdb`
    (very fast SQL on big files), `pytest` (tests). Listed in `requirements.txt`.
- **Pushing to GitHub:** the GitHub login on the Mac is in the macOS keychain, which is locked for
  remote (SSH) sessions. So commits are made on the Mac and **you push them** from your own terminal.

Files: `.gitignore`, `README.md`, `requirements.txt`, `configs/paths.yaml`.

---

## 5. Step 3: The raw data loader

**File:** `src/backtester/data.py`  **Demo:** `scripts/show_chain.py`

**Why:** every later step needs to read the raw files in the same, correct way. A loader puts that logic
in one place.

**The problem:** an option tick file is 4–5 GB. Loading it whole into memory would be slow, and wasteful
when you only need part of the day.

**How it works, piece by piece:**

1. `load_paths()` reads `configs/paths.yaml` so the code knows where the data is.
   `day_file(kind, day)` turns e.g. `("options", "20261202")` into the full file path.
   `available_days()` lists the days that have option tick files.
2. `load_contracts(day)` reads `nifty_D_tokens.csv` and returns, for every token, a **Contract**:
   instrument (future/option), symbol, expiry date, strike, CE/PE, lot size, and whether it is the
   current or the far expiry.
3. `iter_option_ticks(day, start, end)` and `iter_futures_ticks(...)` **stream** the files: they read one
   line at a time and hand back one **Tick** at a time, instead of loading everything. Each Tick has
   time, token, symbol, expiry, strike, CE/PE, last price, last trade size, volume, open interest, and the
   order book as two lists: bids `[(price, qty), ...]` and asks `[(price, qty), ...]`, best first.
   Empty book levels (price 0, qty 0) are dropped. Empty cells become "nothing" (`None`) instead of 0,
   so missing data is never mistaken for a real zero.
   Because the file is in time order, reading **stops as soon as it passes the `end` time**, which is
   what makes "give me the market at 09:30" fast.
4. Each Tick can give its `best_bid`, `best_ask` and `mid` (the halfway point between best bid and best ask).
5. `chain_at(day, time)` builds the **option chain at a moment**: it reads the day up to that time and keeps
   only the latest update of each contract.

`scripts/show_chain.py` prints that chain around the at-the-money strike, for example:

```
python scripts/show_chain.py 20261202 09:30:00 --width 6
NIFTY chain 2026-12-02 09:30:00 expiry 2026-12-08 ...
 CE bid  CE ask  CE ltp  CE OI   | strike  | PE bid  PE ask  PE ltp  PE OI
 201.45  201.60  201.50  5281315 | 25700   | 229.00  229.40  229.00  6238700
 178.75  178.95  178.65  2462850 | 25750*  | 257.05  257.65  257.15  1460680
```

**Limitation found:** plain Python takes ~10 s to read the first 15 minutes of a day, so a full day takes
minutes. That is fine for looking at the data, but too slow for repeated work. This is why step 6 saves
cleaned data as **Parquet** (a compressed, column-based file format) and uses **DuckDB**, which reads a
whole day in seconds.

---

## 6. Step 4: Downloading contract masters from the ERP

**File:** `src/backtester/contracts.py` (download part)  **Settings:** `configs/erp.json`
**Run:** `python scripts/build_contracts.py 2026-12`

**Why:** the tick data only knows contracts by a number (`token`). To know what a token *is*
(which index, expiry, strike, CE/PE, lot size), you need NSE's **contract master**: a daily file listing
every F&O contract on the exchange. The task was to fetch these from the company **ERP** service, using
its token, for the backtesting month, and use them to list the full option chain for NIFTY and BANKNIFTY.

**How the download works:**

1. The ERP is a web service on the office network (`http://192.168.102.166:2060/v1/file-content?api_type=erp`).
   We send it a request (`POST`) saying which file we want: `{"outer": "Common", "segment": "FO",
   "filename": "NSE_FO_contract_14122026.csv.gz"}`, with an `auth-token` header.
2. **The token** is read at run time from the environment variable `ERP_AUTH_TOKEN`, or from the token
   file already on the Mac (`~/.config/spike_live/erp_token`). It is **never printed, logged or stored
   in the repository**. (`auth_token()`)
3. The ERP replies either with the compressed file itself, or with a JSON message containing the file
   encoded as text (base64). `_gzip_from_reply()` handles both, and checks the result really is a gzip file.
4. The file is saved **unchanged** into `/Volumes/MySSD/nishka/masters/`. It is first written as `.part`
   and only renamed when complete, so a half-downloaded file is never mistaken for a good one.
   If the file is already there, it is not downloaded again. (`download_master()`)
5. The ERP sometimes answers "server busy" (HTTP 502/504). The code **retries up to 4 times**, waiting a bit
   longer each time.
6. `download_range(start, end)` tries every weekday in a date range.

**Result:** masters from 26 Oct to 15 Dec 2026 were downloaded (~2 MB each, 70 MB total).

### Two rules we worked out from the masters

**Rule 1: which master to use for which trading day.**
A master named with date D is published **after the market closes on D**, for trading on the **next**
day. We proved it: the master dated 30 Nov still lists NIFTY options expiring 1 Dec, while the one dated
1 Dec no longer does. So for trading day D we use the master of the previous trading day (a Monday uses
Friday's). If that one is missing, the code goes back up to 7 days. (`master_for_trade_date()`,
settings `master_lag_days: 1`, `master_lookback_days: 7`)

**Rule 2: holidays.** NSE publishes a master after every trading session. The ERP had **no master** for
10 Nov and 24 Nov 2026, so those days had no session: they are holidays. **You confirmed this.** They are
recorded in `configs/nse_holidays.txt`, and the code can also infer holidays on its own from missing
masters (`inferred_holidays()`).

---

## 7. Step 5: Building the contract lists (NIFTY + BANKNIFTY)

**File:** `src/backtester/contracts.py` (`build_contracts`, `write_contracts`, `summarize`)
**Run:** `python scripts/build_contracts.py 2026-11` (any month)

**Why:** the backtester needs, for each trading day, the complete list of what *could* be traded.

**How:** for each trading day, take the right master (rule 1) and keep every row that is:

- for **NIFTY or BANKNIFTY**;
- an index future (`FUTIDX`) or index option (`OPTIDX`);
- **not deleted** (the master's delete flag is not `Y`);
- **not expired** (expiry on or after that trading day);
- for options: a real CE or PE.

The NSE master uses its own conventions, which the code converts:

| Master column | Meaning | Conversion |
|---|---|---|
| `FinInstrmId` | token (matches the tick data) | as is |
| `TckrSymb` | underlying (NIFTY / BANKNIFTY) | |
| `FinInstrmNm` | FUTIDX / OPTIDX | |
| `StockNm` | trading symbol | |
| `XpryDt` | expiry | it is **seconds since 1 Jan 1980** (NSE's clock), converted to a date |
| `StrkPric` | strike | in **paise**, divided by 100 to get rupees |
| `OptnTp` | CE / PE | |
| `NewBrdLotQty` | lot size | |
| `BidIntrvl` | tick size (minimum price step) | in paise, divided by 100 |
| `DelFlg` | Y = deleted | used to filter |

**Output:** `/Volumes/MySSD/nishka/contracts/YYYYMM/contracts_YYYYMMDD.csv` (one per trading day) and
`contracts_YYYYMM.csv` (whole month). Columns: `trade_date, underlying, token, instrument, symbol,
expiry, strike, option_type, lot_size, tick_size, master_file` (the last one says which master was used).

**Numbers:**

- **November 2026:** 19 trading days (2–30 Nov, minus the 10 and 24 Nov holidays), 6,325–7,254 contracts per day,
  130,226 rows for the month.
- **December 2026:** 12 trading days (1–16 Dec), ~6,800–7,100 per day, 82,894 rows.
- Example, 2 Dec: NIFTY 4,233 contracts, BANKNIFTY 2,701.
- NIFTY: weekly (Tuesday) expiries plus monthly, quarterly and long-dated ones up to June 2031, lot 65.
- BANKNIFTY: monthly expiries only (23 Nov, 29 Dec, 25 Jan, ...), lot 30.
- November's NIFTY monthly expiry was 23 Nov (Monday), moved forward because 24 Nov was a holiday.

**Check:** every token in the raw tick data's own lists (984 on 2 Dec, 926 on 9 Dec) appears in our lists
with the **same symbol, expiry, strike and lot size**: 0 missing, 0 different.

---

## 8. Step 6: Cleaning the data

**File:** `src/backtester/clean.py`  **Run:** `python scripts/clean_day.py 20261202` or `... all`

**Why:** raw market data contains repeated rows, empty or odd quotes, and moments where the recording
stopped. If you don't deal with these, a backtest can "buy" at a price that never really existed, or
treat a frozen recording as a calm market.

**Input:** the raw `nifty_option_ticks_D.csv` and `nifty_futures_D.csv` (only read).
**Output, per day, in `/Volumes/MySSD/nishka/clean_v1/D/`:**

| File | What it is |
|---|---|
| `options.parquet` | Cleaned option ticks (~630 MB per day instead of 4.8 GB of CSV) |
| `futures.parquet` | Cleaned futures ticks |
| `gaps.csv` | Every moment the recording stopped for more than 2 seconds |
| `report.txt` | How many rows each rule removed or flagged |

It uses DuckDB, so a whole day takes ~7–10 seconds. If a day's folder already exists, the code refuses
to overwrite it (bump the version instead).

### The 8 rules, and why each one exists

1. **Market hours only: 09:15:00 to 15:40:00** (your choice). Ticks outside are removed.
   *Why:* before the open and after the close, prices are not tradable in the normal way.
   *(Note: the recording itself stops at ~15:29:59 every day, so in practice nothing between 15:30 and 15:40 exists yet.)*
2. **Proper types.** Times become real timestamps, prices become decimal numbers, quantities whole numbers,
   empty cells become "missing" (not zero). *Why:* so maths and time comparisons are correct.
3. **Slimmer option rows.** The raw option file repeats the futures' full order book on every option row.
   Those 20 columns are dropped from the options; the futures file already has them. *Why:* saves space,
   avoids two copies of the same thing.
4. **Remove exact repeats.** If a contract's new row is identical to its previous row (same price, trade,
   volume, OI and all 5 levels of the book), it carries no new information and is removed.
   (The `spot` column is not compared.) *Why:* repeats inflate the data and fake "activity".
5. **Flag bad quotes; don't delete them.** A flag is an extra 0/1 column. The rows stay.
   - `flag_crossed`: best bid **above** best ask (impossible in a normal market)
   - `flag_locked`: best bid **equal** to best ask
   - `flag_one_sided`: only buyers or only sellers are showing
   - `flag_empty_book`: no buyers and no sellers at all
   - `flag_bad_ltp`: last traded price is missing or ≤ 0 (usually a contract that hasn't traded yet today)

   *Why flag and not delete:* you decide later, in the backtest, how to treat them (e.g. "don't trade on a
   one-sided book"), and nothing is lost.
6. **Recording gaps.** If **no tick at all** (options and futures together) arrives for more than
   **2 seconds** during market hours, that is recorded in `gaps.csv` (start, end, duration). Each
   contract's **first update after a gap** gets `after_gap = 1`. *Why:* after a gap, the next price may
   have jumped; you don't want to treat that jump as one normal second of movement.
7. **Helpful extra columns:** `mid` = (best bid + best ask) / 2, `spread` = best ask − best bid,
   `spread_pct` = spread as a % of mid. Only filled when both sides of the book exist.
8. **A report per day** with all counts (see below).

Each row also keeps `raw_row` (its line number in the original file), so any clean row can be traced back.

### Results for all 6 days

| Day | Option rows in → out | Repeats removed | Futures rows out | Gaps > 2 s |
|---|---|---|---|---|
| 2 Dec | 10,778,498 → 9,999,664 | 778,834 | 57,065 | 0 |
| 3 Dec | 10,643,919 → 9,908,211 | 735,708 | 57,153 | 0 |
| 4 Dec | 10,981,054 → 10,219,522 | 761,532 | 57,185 | 0 |
| 7 Dec | 10,794,305 → 9,947,739 | 846,566 | 54,265 | 5 (64 s in total, longest 27.5 s) |
| 9 Dec | 9,191,856 → 8,494,869 | 696,987 | 54,532 | 19 (207 s, longest 26.1 s) |
| 10 Dec | 9,120,860 → 8,422,543 | 698,317 | 56,223 | 35 (297 s, longest 38.1 s) |

Flags on 2 Dec (options): crossed 0, locked 0, one-sided 365, empty book 24, bad last price 142,861 (1.4%).
Futures had no flags at all.

**Check:** our gaps for 10 Dec match the old pipeline's outage list exactly (e.g. 09:24:48.233 → 09:24:50.547),
an independent confirmation that the gap rule works.

---

## 9. Step 7: What we learned about the data (EDA findings)

EDA = exploratory data analysis: looking at the data to understand it before modelling.

1. **Only NIFTY, only 6 days** (2–10 Dec 2026, 8 Dec missing). Enough to build and test the machinery,
   **not enough to prove a strategy works**.
2. **The tick data covers only part of the option chain.** On 2 Dec, 982 options were in the day's
   token list, but only **504 have any ticks**. The other 478 (far-away strikes like 18,550) never appear,
   because the recording was filtered to ~506 instruments. So the data covers a band of strikes around
   the current price, not the whole chain. On 2 Dec the traded strikes span 22,050–28,700 for the 8 Dec
   expiry (268 contracts) and 22,850–28,700 for 15 Dec (236).
3. **About 7% of option rows are exact repeats** (removed in cleaning).
4. **Order books are almost always healthy:** no crossed or locked quotes on any day; one-sided or empty
   books are a tiny fraction.
5. **About 0.5–1.4% of option rows have no valid last price**: contracts that haven't traded yet that day.
6. **Recording gaps exist on 7, 9 and 10 Dec** (up to 38 seconds), none on 2–4 Dec.
7. **Important: the raw `spot` column is NOT the NIFTY index.** It equals the DEC futures' last traded
   price on **every** row checked (2,000 out of 2,000 sampled), and its `spot_time` is the futures tick's time.
   The raw feed has no index ticks at all. Consequences:
   - We **don't use** the raw `spot`.
   - Instead we compute our own "synthetic underlying" from option prices (see step 8, put-call parity).
   - The old pipeline's `atm_strike` / `moneyness` columns were computed from this wrong "spot", so they
     are off by about 2 strikes. They are still in `clean_v1` but **not used**.
8. **The DEC future trades about 87 points above** the synthetic underlying (range 74–103 points on 2 Dec).
   That is normal: the future expires 29 Dec, so its price includes ~4 weeks of interest cost.
9. **2 Dec, the day chosen for modelling:** NIFTY fell about 175 points (futures from ~25,906 to 25,733,
   low ~25,660). The ATM straddle (ATM call + ATM put, 8 Dec expiry) cost roughly ₹395–430 at the times we checked
   (e.g. ₹424 at 09:20, ₹396 at 15:25).

---

## 10. Step 8: Feature engineering and the target

**File:** `src/backtester/features.py`  **Run:** `python scripts/build_features.py 20261202`
**Input:** `clean_v1/20261202/` **Output:** `/Volumes/MySSD/nishka/features_v1/20261202/features.parquet` + `report.txt`
**Day used:** 2 Dec 2026 only (your choice). **Horizon:** 1 minute (your choice).

### Why a feature table

Models can't read millions of irregular ticks. We turn the day into a **regular table: one row per second**
(09:15:01 to 15:29:59 = **22,499 rows**). Each row describes the market at that second using numbers
called **features**, plus the **target**: what happened in the next minute.

### The most important rule: no peeking into the future

The row for 10:00:00 is built **only from ticks that arrived before 10:00:00**. Technically, every tick is
assigned to the *next* whole second (a tick at 09:59:59.450 belongs to the 10:00:00 row), and if nothing
happened in a second, the last known value is carried forward.

**Checked by hand:** the 10:00:00 row uses the futures tick from 09:59:59.450 (nothing later), and the
target recomputed directly from the ticks matches exactly (−6.623 bp).

### Units

Returns are in **basis points (bp)**: 1 bp = 0.01%. On NIFTY at ~25,800, 1 bp ≈ 2.6 points.

### The target (what we want to predict)

- `target_ret_60s`: how much the **DEC futures mid price** moves over the **next 60 seconds**, in bp.
  This is the "how much" version (regression).
- `target_dir_60s`: the "which way" version (classification):
  **+1 (up)** if the move is more than +2 bp, **−1 (down)** if less than −2 bp, **0 (flat)** otherwise.
  The ±2 bp "dead band" (~±5 points) stops tiny noise being counted as a real move.
- The last 60 seconds of the day have no target (there is no "next minute").

*Why the futures mid?* It is the most liquid NIFTY instrument we have, updates constantly, and the mid
is fairer than the last trade, which jumps between buyers and sellers.

### Train / test split

With one day, we split by **time** (never shuffle, or the model would learn from the future):

| Part | Time | Rows | Up | Flat | Down | Typical 60 s move |
|---|---|---|---|---|---|---|
| train | 09:15:01–13:29:00 | 15,239 | 22.0% | 53.1% | 24.9% | ±3.2 bp |
| gap | 13:29:01–13:29:59 | 59 | (not used) | | | |
| test | 13:30:00–15:29:59 | 7,140 | 18.4% | 60.1% | 21.5% | ±2.7 bp |

The **gap** exists because a training row at 13:29:30 looks ahead to 13:30:30, which is inside the test
period. Leaving those rows out keeps train and test completely separate. The `split` column says which
part each row is in.

### The features (48), in plain words

Abbreviations: **fut** = the DEC NIFTY future, **jan** = the JAN NIFTY future,
**mid** = halfway between best buy and best sell price.

#### A. Futures price behaviour (`futures_features()`)

| Feature | Plain meaning |
|---|---|
| `fut_mid` | Futures mid price right now |
| `fut_ret_1s`, `_5s`, `_15s`, `_60s`, `_300s` | How much the price moved over the last 1 s, 5 s, 15 s, 1 min, 5 min (bp). Momentum |
| `fut_vol_60s`, `fut_vol_300s` | How jumpy the price has been over the last 1 / 5 min (standard deviation of 1-second moves) |
| `fut_from_open_bp` | How far above/below the day's first price we are |
| `fut_from_high_bp` | How far below the day's highest price so far |
| `fut_from_low_bp` | How far above the day's lowest price so far |
| `fut_vwap_gap_bp` | Price vs the exchange's average traded price today (VWAP). Above VWAP = buyers paid up |

#### B. Futures order book (who is waiting to buy/sell)

| Feature | Plain meaning |
|---|---|
| `fut_spread_bp` | Gap between best buy and best sell price. Wider = less liquid / more uncertain |
| `fut_imb_1` | Imbalance at the best price: (buy qty − sell qty) / total. +1 = only buyers waiting, −1 = only sellers |
| `fut_imb_5` | Same, over the top 5 price levels |
| `fut_micro_gap_bp` | "Microprice" minus mid: the price leaning toward the side with less quantity (that side is more likely to be eaten first) |
| `fut_bid_depth_chg_5s`, `fut_ask_depth_chg_5s` | % change in total buy / sell quantity (5 levels) over the last 5 s |

#### C. Futures trading activity

| Feature | Plain meaning |
|---|---|
| `fut_volume_5s/15s/60s` | How many units traded in the last 5 s / 15 s / 1 min |
| `fut_signed_vol_ratio_5s/15s/60s` | Of that volume, net share that was **buyers hitting sellers** (+) vs **sellers hitting buyers** (−). Each trade is classed by whether it happened at the ask (buyer-driven) or at the bid (seller-driven) |
| `fut_ntrades_5s/15s/60s` | Number of trades in the last 5 s / 15 s / 1 min |
| `fut_oi_chg_60s` | Change in futures open interest over the last minute (new positions opened or closed) |

#### D. Spreads between related prices

| Feature | Plain meaning |
|---|---|
| `cal_spread` | JAN future minus DEC future (the "calendar spread") |
| `cal_spread_chg_60s` | Its change over the last minute |
| `basis` | DEC future minus our synthetic underlying (see E) |
| `basis_chg_60s` | Its change over the last minute |

#### E. Options (nearest expiry, 8 Dec) (`options_features()`)

First, the **synthetic underlying**. Because there is no real index price (EDA finding 7), we compute
one from the options using **put-call parity**: for any strike K, *forward price ≈ K + call price − put price*.
The code starts from the futures price, picks the nearest strike, computes the forward, picks the strike
nearest that forward, and repeats 3 times. The result tracks where options traders price NIFTY for 8 Dec.

| Feature | Plain meaning |
|---|---|
| `underlying_fwd` | The synthetic NIFTY level from put-call parity |
| `underlying_ret_60s` | How much it moved over the last minute (bp) |
| `atm_strike` | The strike nearest to it: "at the money" |
| `atm_straddle` | Price of the ATM call + ATM put: what the market charges for a move in either direction |
| `atm_straddle_ret_60s` | Its change over the last minute: is protection getting more or less expensive? |
| `atm_straddle_pct` | Straddle as % of the underlying (comparable across price levels) |
| `call_put_skew_atm_bp` | (ATM call − ATM put) relative to the underlying |
| `pcr_oi` | Put/call ratio of open interest across the whole near-expiry chain: >1 = more puts held than calls |
| `pcr_volume` | Same with today's traded volume |
| `pcr_oi_chg_60s` | Change in the OI put/call ratio over the last minute |
| `ce_oi_chg_atm_band_60s` | Change in call OI over the last minute, in the 11 strikes around ATM (ATM ± 5 strikes) |
| `pe_oi_chg_atm_band_60s` | Same for puts |
| `oi_chg_put_minus_call_60s` | Put OI change minus call OI change near ATM |

Option prices use the mid; if a contract hasn't updated in a second, its last known values are carried forward.

#### F. Time

| Feature | Plain meaning |
|---|---|
| `secs_since_open` | Seconds since 09:15 |
| `secs_to_close` | Seconds until 15:30 |
| `days_to_expiry` | Days (fractional) until the 8 Dec expiry at 15:30 |

### `report.txt`: first look at the features

For each feature, the report shows the share of missing values (all small, at most 1.3%) and how strongly
it moves with the next-minute return **on the training part only** (rank correlation, −1 to +1; values
around 0.1–0.2 are notable for second-by-second market data).

Strongest on 2 Dec:

| Feature | Correlation | Reading |
|---|---|---|
| `basis_chg_60s` | −0.20 | If the future rose faster than the options-implied price in the last minute, it tends to fall back in the next minute |
| `basis` | −0.19 | Same idea, in level |
| `oi_chg_put_minus_call_60s` | +0.16 | More puts being added near ATM than calls → price tended to rise next |
| `pcr_oi` | −0.15 | |
| `underlying_ret_60s` | +0.13 | The options-implied price tends to move first, the future follows |

**Careful:** the first two could be real (options lead futures), or an artefact of option quotes that
update less often. This needs proper testing. Also, "level" features (`fut_mid`, `atm_strike`,
`underlying_fwd`, `secs_since_open`, `secs_to_close`, `days_to_expiry`, `fut_from_open/high_bp`) only look
useful because 2 Dec was a falling day; they would mislead a model on other days and should probably be
dropped before modelling (your decision).

---

## 11. Decisions taken and who took them

| Decision | Choice | By |
|---|---|---|
| Work on the Mac, code on the SSD | `/Volumes/MySSD/nishka/backtester` | you |
| GitHub account/repo | `Nishka-ANV/backtesting` | you |
| Build from scratch, don't reuse old pipeline code | yes | you |
| Read raw CSVs, never modify raw data | yes | you |
| Cleaned data in a new versioned folder | `clean_v1` | you |
| Cleaning rules | the 8 rules above, bad quotes flagged (not deleted), 2 s gap threshold, Parquet | you (accepted proposal) |
| Market hours | 09:15–15:40 | you |
| Holidays 10 and 24 Nov 2026 | confirmed | you |
| Which master for which day | previous session's master | derived from data |
| Underlying | synthetic put-call parity forward (raw `spot` is the futures price) | derived from data |
| Day for modelling | 2 Dec 2026 only | you |
| Horizon | 1 minute | you |
| One row per second, futures direction target with ±2 bp, feature groups A–F, time split at 13:30 | suggested defaults, **not yet confirmed by you** | Claude (proposal) |

---

## 12. Known limitations

- **One day of data for modelling.** Any pattern found may not repeat on other days.
- **No real index (spot) price.** We rely on the synthetic forward from options.
- **Option chain coverage is partial** (~half the strikes have ticks).
- **No BANKNIFTY tick data**, even though the contract lists include BANKNIFTY.
- **8 Dec (an expiry day) has no tick data.**
- **Recording stops at ~15:29:59**, so the 15:30–15:40 window is empty.
- **Carried-forward values:** an illiquid option's last price is reused until it updates, which can make
  it look stale.
- Steps that read the old pipeline's columns (`atm_strike`, `moneyness`, etc. in `clean_v1`) should not
  be trusted; our own versions are in `features_v1`.

---

## 13. What comes next

(Nothing below has been built yet.)

5. Finalise features and target: drop the level features? Direction (±2 bp) or size of the move?
6. Add option features: our own implied-volatility calculator (ATM IV, skew, IV change) and option
   order-book spreads/imbalance near ATM.
7. Feature selection on the training part only; remove near-duplicates.
8. Simple models: "always predict the most common class" baseline, then logistic regression.
9. Stronger model: gradient boosting, plus which features matter.
10. Turn predictions into trades: entry threshold, hold 60 s, futures or ATM option, real bid/ask fills,
    NSE costs, 1 lot → P&L, hit rate, drawdown, trade log.
11. One-page results report, with the one-day caveat.

---

## 14. Glossary

| Term | Meaning |
|---|---|
| **Tick** | One update of a contract's price/order book |
| **Token** | NSE's numeric id for a contract; the tick files use it instead of names |
| **Contract master** | NSE's daily list of all F&O contracts with their details |
| **ERP** | The company's internal service that serves the contract masters |
| **Future** | Contract to buy/sell NIFTY at a set price on its expiry date |
| **Option (CE / PE)** | Call (CE) = right to buy; Put (PE) = right to sell, at the strike price, until expiry |
| **Strike** | The price at which an option can be exercised |
| **Expiry** | The date a contract ends |
| **Lot size** | Minimum tradable quantity (NIFTY 65, BANKNIFTY 30) |
| **Tick size** | Smallest allowed price step |
| **Bid / ask** | Best price someone is willing to buy at / sell at |
| **Mid** | (bid + ask) / 2 |
| **Spread** | ask − bid |
| **Order book (5 levels)** | The top 5 buy prices and top 5 sell prices with their quantities |
| **LTP** | Last traded price |
| **Volume** | Total quantity traded so far today |
| **OI (open interest)** | Number of contracts currently held open |
| **ATM (at the money)** | The strike closest to the current price |
| **Straddle** | Buying (or selling) the call and put at the same strike |
| **Put-call parity** | Call − Put = Forward − Strike; lets us infer the underlying price from option prices |
| **Basis** | Futures price minus the underlying price |
| **Calendar spread** | Next-month future minus current-month future |
| **VWAP** | Volume-weighted average price of today's trades |
| **Basis point (bp)** | 0.01% |
| **Parquet** | A compressed, column-based file format, much faster than CSV |
| **DuckDB** | A database engine that runs SQL directly on files, very fast |
| **Feature** | A number describing the market at a moment, used as model input |
| **Target** | What the model tries to predict (here: next-minute futures move) |
| **Leakage** | Accidentally using future information in a feature; makes results look falsely good |
| **Train / test split** | Learn on one part of the data, check on a part the model never saw |

---

## 15. Commit history

| Commit | What |
|---|---|
| `b8b8e75` | Project skeleton: folders, `.gitignore`, paths config |
| `7d925a4` | Raw CSV data loader (`data.py`) and option chain viewer (`show_chain.py`) |
| `262b7a0` | Python environment documented, `requirements.txt` |
| `986cf39` | ERP contract-master loader and NIFTY/BANKNIFTY contract lists (`contracts.py`, `build_contracts.py`, `erp.json`) |
| `8fea225` | Data cleaner (`clean.py`, `clean_day.py`) |
| `13bda54` | Cleaner keeps 09:15–15:40 |
| `d6e2a4a` | Feature table and 60 s target (`features.py`, `build_features.py`) |
| `9593440` | Confirmed NSE holidays file |
