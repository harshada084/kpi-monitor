
from pathlib import Path

import duckdb
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw" / "online_retail_II.xlsx"
DB = ROOT / "db" / "retail.duckdb"
OUTPUT = ROOT / "data" / "processed" / "daily_kpis.csv"

# different copies of this dataset use slightly different column names
NAMES = {
    "invoice": "invoice", "invoiceno": "invoice", "stockcode": "stock_code",
    "description": "description", "quantity": "quantity",
    "invoicedate": "invoice_date", "price": "price", "unitprice": "price",
    "customerid": "customer_id", "country": "country",
}

DAILY_KPIS = """
CREATE OR REPLACE TABLE daily_kpis AS
WITH product_lines AS (
    -- real products have codes starting with 5 digits (skips postage, fees etc.)
    SELECT *, upper(invoice) LIKE 'C%' AS is_cancelled, CAST(quantity * price AS DOUBLE) AS amount
    FROM sales
    WHERE regexp_matches(stock_code, '^[0-9]{5}') AND price > 0
),
daily AS (
    SELECT
        CAST(invoice_date AS DATE) AS day,
        coalesce(SUM(amount) FILTER (WHERE NOT is_cancelled AND quantity > 0), 0) AS revenue,
        COUNT(DISTINCT invoice) FILTER (WHERE NOT is_cancelled AND quantity > 0) AS orders,
        coalesce(SUM(quantity) FILTER (WHERE NOT is_cancelled AND quantity > 0), 0) AS units,
        coalesce(-SUM(amount) FILTER (WHERE is_cancelled), 0) AS cancelled_value
    FROM product_lines
    GROUP BY 1
)
SELECT
    day,
    ROUND(revenue, 2) AS revenue,
    orders,
    units,
    ROUND(revenue / nullif(orders, 0), 2) AS avg_order_value,
    ROUND(cancelled_value, 2) AS cancelled_value
FROM daily
ORDER BY day
"""


def load_excel():
    print("Reading Excel file. This can take several minutes...")
    sheets = list(pd.read_excel(RAW, sheet_name=None).values())
    for sheet in sheets:
        sheet.columns = [NAMES[c.replace(" ", "").lower()] for c in sheet.columns]
    sheets.sort(key=lambda s: s["invoice_date"].min())

    # the two yearly sheets can overlap, so keep overlapping dates only once
    removed = 0
    for position in range(len(sheets) - 1):
        next_start = sheets[position + 1]["invoice_date"].min()
        keep = sheets[position]["invoice_date"] < next_start
        # the overlap should hold the same number of rows in both sheets
        in_this_sheet = int((~keep).sum())
        in_next_sheet = int((sheets[position + 1]["invoice_date"]
                             <= sheets[position]["invoice_date"].max()).sum())
        print(f"Overlap check: {in_this_sheet:,} rows vs {in_next_sheet:,} rows"
              " (these should match)")
        removed += in_this_sheet
        sheets[position] = sheets[position][keep]

    data = pd.concat(sheets, ignore_index=True)
    for column in ["invoice", "stock_code", "description", "country"]:
        data[column] = data[column].astype("string")
    data["customer_id"] = data["customer_id"].astype("Int64")
    return data, removed


def main():
    if not RAW.exists():
        raise SystemExit(f"File not found: {RAW}")
    data, removed = load_excel()

    DB.parent.mkdir(exist_ok=True)
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(DB))
    con.register("data", data)
    con.execute("CREATE OR REPLACE TABLE sales AS SELECT * FROM data")
    con.execute(DAILY_KPIS)

    def count(where):
        return con.execute(f"SELECT COUNT(*) FROM sales WHERE {where}").fetchone()[0]

    first, last, days = con.execute(
        "SELECT MIN(day), MAX(day), COUNT(*) FROM daily_kpis").fetchone()
    print(f"Overlapping rows removed:  {removed:,}")
    print(f"Rows loaded:               {count('true'):,}")
    cancelled = count("upper(invoice) LIKE 'C%'")
    print(f"Cancellation rows:         {cancelled:,}")
    print(f"Rows with no customer ID:  {count('customer_id IS NULL'):,}")
    print(f"Days with data:            {days} ({first} to {last})")

    target = str(OUTPUT).replace("'", "''")
    con.execute(f"COPY daily_kpis TO '{target}' (HEADER, DELIMITER ',')")
    print("\nLast 5 days:")
    print(con.sql("SELECT * FROM daily_kpis ORDER BY day DESC LIMIT 5"))
    con.close()
    print(f"Saved to {OUTPUT}")


if __name__ == "__main__":
    main()
