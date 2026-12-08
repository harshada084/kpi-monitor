
import csv
import random
from pathlib import Path

import duckdb
import pandas as pd

import find_anomalies as fa

ROOT = Path(__file__).resolve().parent.parent
OUTPUT = ROOT / "reports" / "monitor_tuning.csv"

N_INJECTED = 30        # days to change
MIN_GAP_DAYS = 14      # keep changed days apart so they don't disturb each other's baseline
MIN_HISTORY_DAYS = 60  # skip the first days, which have no baseline yet
SIZES = {"drop 60%": 0.4, "drop 80%": 0.2, "rise 50%": 1.5, "rise 100%": 2.0, "rise 200%": 3.0}

# (name, metric to watch, z limit, minimum change)
RULES = [
    ("A: revenue, current settings", "revenue", 3.0, 0.30),
    ("B: revenue, stricter", "revenue", 4.0, 0.50),
    ("C: revenue minus largest invoice, current", "revenue_ex_top", 3.0, 0.30),
    ("D: revenue minus largest invoice, stricter", "revenue_ex_top", 4.0, 0.50),
]

QUERY = """
WITH invoices AS (
    SELECT CAST(invoice_date AS DATE) AS day, invoice, SUM(quantity * price) AS amount
    FROM sales
    WHERE regexp_matches(stock_code, '^[0-9]{5}') AND price > 0
      AND upper(invoice) NOT LIKE 'C%' AND quantity > 0
    GROUP BY 1, 2
)
SELECT day,
       SUM(amount) AS revenue,
       SUM(amount) - MAX(amount) AS revenue_ex_top   -- the day without its largest invoice
FROM invoices
GROUP BY day
ORDER BY day
"""


def load():
    con = duckdb.connect(str(fa.DB), read_only=True)
    data = con.execute(QUERY).df()
    con.close()
    data["day"] = pd.to_datetime(data["day"])
    data = data.set_index("day")
    return data.iloc[:-1]  # the final day is incomplete


def pick_days(days, seed=42):
    rng = random.Random(seed)  # same seed, so the same days every run
    candidates = list(days[MIN_HISTORY_DAYS:])
    rng.shuffle(candidates)
    chosen = []
    for day in candidates:
        if all(abs((day - other).days) >= MIN_GAP_DAYS for other in chosen):
            chosen.append(day)
        if len(chosen) == N_INJECTED:
            break
    return chosen


def flagged(series, metric, z, change):
    return {pd.Timestamp(r["day"]) for r in fa.check_metric(series, metric, z, change)}


def main():
    data = load()
    chosen = pick_days(list(data.index))
    print(f"Days checked: {len(data)}. Days changed for the test: {len(chosen)}.")
    print("Flags per 100 days is measured on the real data, so it includes real events.\n")

    header = f"{'rule':<45}{'flags/100 days':>15}" + "".join(f"{name:>14}" for name in SIZES)
    print(header)
    rows = []
    for name, metric, z, change in RULES:
        base = flagged(data[metric], metric, z, change)
        per_100 = 100 * len(base) / len(data)
        # days already flagged without any change are left out of the count
        eligible = [d for d in chosen if d not in base]
        results = {}
        for size_name, factor in SIZES.items():
            changed = data[metric].copy()
            changed.loc[eligible] = changed.loc[eligible] * factor
            found = flagged(changed, metric, z, change)
            results[size_name] = f"{sum(d in found for d in eligible)}/{len(eligible)}"
        print(f"{name:<45}{per_100:>15.1f}" + "".join(f"{results[s]:>14}" for s in SIZES))
        rows.append({"rule": name, "flags_per_100_days": round(per_100, 1), **results})

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    with open(OUTPUT, "w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    print(f"\nSaved to {OUTPUT}")


if __name__ == "__main__":
    main()
