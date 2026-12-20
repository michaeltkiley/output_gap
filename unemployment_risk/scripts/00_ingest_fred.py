#!/usr/bin/env python3
"""Pull raw FRED series used by the unemployment-risk models into data/fred.duckdb.

Uses FRED's keyed API when FRED_API_KEY is set, else the public fredgraph.csv endpoint. Latest
revised vintage only -- matches ../edo and ../rstar's choice.

Series chosen to match Kiley (2021), "Unemployment Risk", JMCB, and to
cover the paper's 1965:Q1 start (ruling out DBAA/BAA10Y/DGS10, which only
begin in 1986/1986/1962 -- BAA and GS10 are the long-run monthly series
Moody's/Treasury-yield equivalents, still updated today):
  UNRATE      civilian unemployment rate
  PCEPI       PCE price index (for 4-quarter inflation)
  BAA         Moody's Seasoned Baa Corporate Bond Yield (monthly, since 1919)
  GS10        10-Year Treasury Constant Maturity Rate (monthly, since 1953)
  FEDFUNDS    Effective federal funds rate (monthly, since 1954)
  QUSPAM770A  BIS credit-to-GDP ratio, private non-financial sector, US (quarterly)
"""
import argparse
import csv
import io
import sys
from pathlib import Path

import duckdb
import os
import requests

REPO_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = REPO_ROOT / "data" / "fred.duckdb"

FRED_SERIES = {
    "UNRATE": "unemployment_rate",
    "PCEPI": "pce_price_index",
    "BAA": "baa_corporate_yield",
    "GS10": "treasury_10yr_yield",
    "FEDFUNDS": "fed_funds_rate",
    "QUSPAM770A": "credit_to_gdp_ratio",
}

FRED_CSV_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"


FRED_API_URL = "https://api.stlouisfed.org/fred/series/observations"


def fred_csv_text(series_id: str) -> str:
    """Two-column CSV (date, value; '.' = missing) for one FRED series. With FRED_API_KEY set it comes from the keyed API, because
    the no-key fredgraph.csv endpoint has answered HTTP 403 to GitHub's runners since Dec 2026; without a key, or if the API
    fails, it comes from fredgraph.csv. Messages never include the API URL, which holds the key."""
    key = os.environ.get("FRED_API_KEY", "").strip()
    if key:
        try:
            r = requests.get(FRED_API_URL, params=dict(series_id=series_id, api_key=key, file_type="json"), timeout=60)
            r.raise_for_status()
            return f"date,{series_id}\n" + "".join(f"{o['date']},{o['value']}\n" for o in r.json()["observations"])
        except Exception as e:
            code = getattr(getattr(e, "response", None), "status_code", None)
            print(f"FRED API failed for {series_id} ({code or type(e).__name__}); trying fredgraph.csv", file=sys.stderr)
    resp = requests.get(FRED_CSV_URL.format(series_id=series_id), timeout=30)
    resp.raise_for_status()
    return resp.text


def fetch_series(series_id: str) -> list[tuple[str, float]]:
    text = fred_csv_text(series_id)
    reader = csv.reader(io.StringIO(text))
    header = next(reader)
    if len(header) != 2 or header[1] != series_id:
        raise ValueError(f"unexpected response for {series_id}: {text[:200]!r}")
    rows = []
    for row in reader:
        if len(row) != 2:
            continue
        date, value = row
        if value in (".", ""):
            continue
        rows.append((date, float(value)))
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--force", action="store_true", help="refetch even if already updated today"
    )
    args = parser.parse_args()

    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(DB_PATH))
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS fred_raw (
            series_id VARCHAR,
            obs_date DATE,
            value DOUBLE,
            fetched_at TIMESTAMP DEFAULT current_timestamp,
            PRIMARY KEY (series_id, obs_date)
        )
        """
    )

    already_today = {
        r[0]
        for r in con.execute(
            "SELECT DISTINCT series_id FROM fred_raw WHERE fetched_at::DATE = current_date"
        ).fetchall()
    }

    for series_id, name in FRED_SERIES.items():
        if series_id in already_today and not args.force:
            print(f"skip  {series_id:12s} ({name}) -- already fetched today")
            continue
        try:
            rows = fetch_series(series_id)
        except Exception as e:
            print(f"FAIL  {series_id:12s} ({name}): {e}", file=sys.stderr)
            continue
        con.executemany(
            """
            INSERT INTO fred_raw (series_id, obs_date, value)
            VALUES (?, ?, ?)
            ON CONFLICT (series_id, obs_date) DO UPDATE SET
                value = excluded.value, fetched_at = now()
            """,
            [(series_id, d, v) for d, v in rows],
        )
        print(f"OK    {series_id:12s} ({name}): {len(rows)} obs, "
              f"{rows[0][0]}..{rows[-1][0]}")

    con.close()


if __name__ == "__main__":
    main()
