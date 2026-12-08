
from pathlib import Path

import duckdb
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "db" / "retail.duckdb"
FLAGS = ROOT / "data" / "processed" / "flagged_days.csv"
OUTPUT = ROOT / "data" / "processed" / "day_explanations.csv"
HOW_MANY = 12  # days to explain in detail

# same product-line rule as prepare_data.py
LINES = """
SELECT invoice, country, description, quantity, price,
       CAST(quantity * price AS DOUBLE) AS amount,
       upper(invoice) LIKE 'C%' AS is_cancelled
FROM sales
WHERE CAST(invoice_date AS DATE) = ?
  AND regexp_matches(stock_code, '^[0-9]{5}') AND price > 0
"""


def day_types(found):
    """found = {metric: direction} for one day. Returns plain-English labels."""
    labels = []
    if "cancelled_value" in found:
        labels.append("large cancellations")
    if found.get("avg_order_value") == "high" and found.get("orders") != "high":
        labels.append("few very large orders")
    if found.get("orders") == "high":
        labels.append("busy day")
    if found.get("orders") == "low" or found.get("revenue") == "low":
        labels.append("quiet day")
    if found.get("revenue") == "high" and not labels:
        labels.append("high sales")
    return labels or ["other"]


def money(value):
    return f"£{value:,.0f}"


def explain(con, day, typical_revenue):
    lines = con.execute(LINES, [str(day)]).df()
    sold = lines[(~lines["is_cancelled"]) & (lines["quantity"] > 0)]
    cancelled = lines[lines["is_cancelled"]]
    revenue = float(sold["amount"].sum())
    notes = []

    if typical_revenue:
        notes.append(f"Revenue {money(revenue)} (typical {money(typical_revenue)}).")
    else:
        notes.append(f"Revenue {money(revenue)}.")

    if not sold.empty and revenue > 0:
        invoices = sold.groupby(["invoice", "country"])["amount"].sum().sort_values(ascending=False)
        (invoice, country), amount = invoices.index[0], float(invoices.iloc[0])
        notes.append(f"Largest invoice {invoice} ({country}): {money(amount)}"
                     f" = {100 * amount / revenue:.0f}% of the day's revenue.")
        top_line = sold.sort_values("amount", ascending=False).iloc[0]
        notes.append(f"Largest line: {int(top_line['quantity']):,} x {top_line['description']}"
                     f" at £{top_line['price']:.2f} = {money(top_line['amount'])}.")
        countries = sold.groupby("country")["amount"].sum().sort_values(ascending=False)
        notes.append(f"Top country: {countries.index[0]}"
                     f" ({100 * countries.iloc[0] / revenue:.0f}% of revenue).")
    if not cancelled.empty:
        refunds = (-cancelled.groupby("invoice")["amount"].sum()).sort_values(ascending=False)
        notes.append(f"Largest cancellation {refunds.index[0]}: {money(refunds.iloc[0])}"
                     f" (total cancelled {money(refunds.sum())}).")
    return notes


def main():
    if not FLAGS.exists():
        raise SystemExit("Run src/find_anomalies.py first.")
    flags = pd.read_csv(FLAGS, parse_dates=["day"])

    # one row per flagged day: which metrics were flagged, and which way
    per_day = {}
    for row in flags.itertuples():
        per_day.setdefault(row.day, {})[row.metric] = row.direction
    kinds = {day: day_types(found) for day, found in per_day.items()}

    print(f"{len(flags)} flags fall on {len(per_day)} different days.")
    counts = pd.Series([label for labels in kinds.values() for label in labels]).value_counts()
    print("Days by type (a day can have more than one):")
    for label, count in counts.items():
        print(f"  {label:<24}{count:>4}")

    # rank days by pounds involved, so small flags do not crowd out big ones
    money_flags = flags[flags["metric"].isin(["revenue", "cancelled_value"])].copy()
    money_flags["impact"] = (money_flags["value"] - money_flags["typical"]).abs()
    impact = money_flags.groupby("day")["impact"].max().sort_values(ascending=False)
    typical_revenue = flags[flags["metric"] == "revenue"].set_index("day")["typical"].to_dict()

    con = duckdb.connect(str(DB), read_only=True)
    rows = []
    print(f"\nThe {min(HOW_MANY, len(impact))} days with the biggest money impact:")
    for day in impact.head(HOW_MANY).index:
        notes = explain(con, day.date(), typical_revenue.get(day))
        label = " + ".join(kinds[day])
        print(f"\n{day.date()}  [{label}]  impact {money(impact[day])}")
        for note in notes:
            print(f"  - {note}")
        rows.append({"day": day.date(), "type": label,
                     "impact": round(impact[day], 2), "explanation": " ".join(notes)})
    con.close()

    pd.DataFrame(rows).to_csv(OUTPUT, index=False)
    print(f"\nSaved to {OUTPUT}")


if __name__ == "__main__":
    main()