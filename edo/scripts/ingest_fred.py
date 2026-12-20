#!/usr/bin/env python3
"""Pull raw FRED series used by the EDO model into data/fred.duckdb.

Uses FRED's keyed API when FRED_API_KEY is set, else the public fredgraph.csv endpoint. Latest
revised vintage only -- see README for why.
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

# FRED series ID -> short local name. See docs/data_appendix.md for how
# each maps to the model's varobs and the Kiley (2013) data description.
FRED_SERIES = {
    "GDPC1": "real_gdp",
    "DNDGRA3Q086SBEA": "pce_nondur_qty_idx",
    "PCNDGC96": "pce_nondur_chain_dollars",
    "DSERRA3Q086SBEA": "pce_services_qty_idx",
    "PCESVC96": "pce_services_chain_dollars",
    "DDURRA3Q086SBEA": "pce_durables_qty_idx",
    "A008RA3Q086SBEA": "nonres_invest_qty_idx",
    "A011RA3Q086SBEA": "res_invest_qty_idx",
    "PCEPI": "pce_price_index",
    "PCEPILFE": "pce_core_price_index",
    "DDURRG3Q086SBEA": "pce_durables_price_index",
    "HOANBS": "nfb_hours_index",
    "COMPNFB": "nfb_comp_per_hour_index",
    "GDPDEF": "gdp_price_index",
    "UNRATE": "unemployment_rate",
    "FEDFUNDS": "fed_funds_rate",
    "GS2": "treasury_2yr_yield",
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
            print(f"skip  {series_id:20s} ({name}) -- already fetched today")
            continue
        try:
            rows = fetch_series(series_id)
        except Exception as e:
            print(f"FAIL  {series_id:20s} ({name}): {e}", file=sys.stderr)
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
        print(f"OK    {series_id:20s} ({name}): {len(rows)} obs, "
              f"{rows[0][0]}..{rows[-1][0]}")

    con.close()


if __name__ == "__main__":
    main()
