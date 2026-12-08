
from pathlib import Path

import duckdb
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "db" / "retail.duckdb"
OUTPUT = ROOT / "data" / "processed" / "flagged_days.csv"

METRICS = ["revenue", "orders", "avg_order_value", "cancelled_value"]
WEEKS_BACK = 8      # how many earlier weeks to compare with
MIN_HISTORY = 5     # need at least this many of those weeks
Z_LIMIT = 3.0       # how many "normal spreads" away counts as unusual
MIN_CHANGE = 0.30   # and at least 30% different from typical
SCALE_FLOOR = 0.15  # normal spread is at least 15% of the typical value
MIN_SCALE = 1.0     # and at least 1 (avoids dividing by zero)
# Cancellations are zero or small on many days, so their normal spread must
# be at least this share of their overall median. Other metrics need no extra floor.
OVERALL_FLOOR = {"cancelled_value": 0.25}
# fewer cancellations than usual is not a problem, so only high days are flagged
ONLY_HIGH = {"cancelled_value"}


def load_daily():
    con = duckdb.connect(str(DB), read_only=True)
    daily = con.execute("SELECT * FROM daily_kpis ORDER BY day").df()
    last_time = con.execute("SELECT MAX(invoice_date) FROM sales").fetchone()[0]
    con.close()
    daily["day"] = pd.to_datetime(daily["day"])
    return daily.set_index("day"), last_time


def check_metric(series, name, z_limit=Z_LIMIT, min_change=MIN_CHANGE):
    rows = []
    overall_floor = OVERALL_FLOOR.get(name, 0) * float(series.median())
    for day, value in series.items():
        if pd.isna(value):
            continue
        # same weekday, 1 to 8 weeks earlier (holiday gaps simply have no value)
        earlier = [series.get(day - pd.Timedelta(weeks=w)) for w in range(1, WEEKS_BACK + 1)]
        earlier = pd.Series([v for v in earlier if v is not None and not pd.isna(v)], dtype=float)
        if len(earlier) < MIN_HISTORY:
            continue
        typical = float(earlier.median())
        spread = float((earlier - typical).abs().median())  # median absolute deviation
        scale = max(1.4826 * spread, SCALE_FLOOR * abs(typical), overall_floor, MIN_SCALE)
        score = (value - typical) / scale
        if name in ONLY_HIGH and score < 0:
            continue
        change = (value - typical) / typical if typical else float("nan")
        big_change = typical == 0 or abs(change) >= min_change
        if abs(score) >= z_limit and big_change:
            rows.append({
                "day": day.date(), "metric": name, "value": round(value, 2),
                "typical": round(typical, 2),
                "change_pct": round(100 * change, 1) if typical else None,
                "score": round(score, 1),
                "direction": "high" if score > 0 else "low",
            })
    return rows


def main():
    daily, last_time = load_daily()
    # the final day of the data is probably incomplete, so it is not checked
    final_day = daily.index[-1]
    checked = daily.iloc[:-1]
    print(f"Days in data: {len(daily)}. Days checked: {len(checked)}.")
    print(f"Last day ({final_day.date()}) is not checked: the data ends at {last_time}.")

    rows = []
    for metric in METRICS:
        rows += check_metric(checked[metric], metric)
    flags = pd.DataFrame(rows, columns=["day", "metric", "value", "typical",
                                        "change_pct", "score", "direction"])
    if flags.empty:
        print("\nNo flags found.")
        return
    flags = flags.sort_values(["day", "metric"])
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    flags.to_csv(OUTPUT, index=False)

    print("\nFlags per metric:")
    counts = flags.groupby("metric").size().reindex(METRICS, fill_value=0)
    for metric, count in counts.items():
        print(f"  {metric:<18}{count:>4} flagged days"
              f" ({100 * count / len(checked):.0f}% of days checked)")

    print("\nMost extreme flags (top 4 for each metric):")
    flags["size"] = flags["score"].abs()
    top = flags.sort_values("size", ascending=False).groupby("metric").head(4)
    top = top.sort_values(["metric", "size"], ascending=[True, False])
    print(top.drop(columns="size").to_string(index=False))
    flags = flags.drop(columns="size")
    print(f"\nAll {len(flags)} flags saved to {OUTPUT}")


if __name__ == "__main__":
    main()
