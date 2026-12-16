"""
Build the 1-second feature table and 60 s target for a day from clean_v1.

    python scripts/build_features.py 20261202

Output: /Volumes/MySSD/nishka/features_v1/<day>/features.parquet and report.txt
Definitions: src/backtester/features.py
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from backtester.features import build_day  # noqa: E402


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("day", help="YYYYMMDD")
    p.add_argument("--threads", type=int, default=16)
    a = p.parse_args()
    out = build_day(a.day, threads=a.threads)
    print((out / "report.txt").read_text())


if __name__ == "__main__":
    main()
