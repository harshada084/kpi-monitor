
import argparse
import os
import re
from pathlib import Path

import duckdb
import pandas as pd
from dotenv import load_dotenv
from google import genai

import find_anomalies as fa

ROOT = Path(__file__).resolve().parent.parent
REPORTS = ROOT / "reports"

# Rule D from Step 4: watch revenue without the largest invoice, stricter settings
RULE_Z, RULE_CHANGE = 4.0, 0.50
LARGE_INVOICE_SHARE = 0.40   # notice when one invoice is this share of revenue
LARGE_CANCELLATION = 5000    # notice when one cancellation is at least this many pounds

DAILY = """
WITH lines AS (
    SELECT CAST(invoice_date AS DATE) AS day, invoice,
           quantity * price AS amount, upper(invoice) LIKE 'C%' AS is_cancelled
    FROM sales
    WHERE regexp_matches(stock_code, '^[0-9]{5}') AND price > 0
),
invoices AS (
    SELECT day, invoice, SUM(amount) AS amount
    FROM lines WHERE NOT is_cancelled AND amount > 0 GROUP BY 1, 2
),
sold AS (
    SELECT day, SUM(amount) AS revenue, COUNT(*) AS orders, MAX(amount) AS top_invoice
    FROM invoices GROUP BY day
),
cancelled AS (
    SELECT day, -SUM(amount) AS cancelled_value FROM lines WHERE is_cancelled GROUP BY day
)
SELECT s.day, s.revenue, s.revenue - s.top_invoice AS revenue_ex_top,
       s.orders, COALESCE(c.cancelled_value, 0) AS cancelled_value
FROM sold s LEFT JOIN cancelled c USING (day)
ORDER BY s.day
"""

DETAIL = """
SELECT invoice, country, description, quantity, price,
       quantity * price AS amount, upper(invoice) LIKE 'C%' AS is_cancelled
FROM sales
WHERE CAST(invoice_date AS DATE) = ?
  AND regexp_matches(stock_code, '^[0-9]{5}') AND price > 0
"""


def money(value):
    return f"£{value:,.0f}"


def typical_value(series, day):
    """Median of the same weekday in the previous 8 weeks (None if too little history)."""
    earlier = [series.get(day - pd.Timedelta(weeks=w)) for w in range(1, fa.WEEKS_BACK + 1)]
    earlier = [v for v in earlier if v is not None and not pd.isna(v)]
    if len(earlier) < fa.MIN_HISTORY:
        return None
    return float(pd.Series(earlier, dtype=float).median())


def flag_direction(series, metric, day):
    for row in fa.check_metric(series, metric, RULE_Z, RULE_CHANGE):
        if pd.Timestamp(row["day"]) == day:
            return row["direction"]
    return None


def compare(value, typical, formatter):
    """'£12,000 (typical £9,000, +33%)' or '£12,000 (typical not available)'."""
    if typical is None:
        return f"{formatter(value)} (typical not available)"
    if typical == 0:
        return f"{formatter(value)} (typical {formatter(typical)})"
    return f"{formatter(value)} (typical {formatter(typical)}, {100 * (value - typical) / typical:+.0f}%)"


def numbers_in(text):
    return {float(t.replace(",", "")) for t in re.findall(r"\d+(?:,\d{3})*(?:\.\d+)?", text)}


def get_details(con, day):
    lines = con.execute(DETAIL, [str(day.date())]).df()
    sold = lines[(~lines["is_cancelled"]) & (lines["quantity"] > 0)]
    refunds = lines[lines["is_cancelled"]]
    info = {"top_invoice": None, "top_country": None, "top_line": None, "top_cancel": None}
    if not sold.empty:
        revenue = float(sold["amount"].sum())
        invoices = sold.groupby(["invoice", "country"])["amount"].sum().sort_values(ascending=False)
        (invoice, country), amount = invoices.index[0], float(invoices.iloc[0])
        info["top_invoice"] = (invoice, country, amount, amount / revenue)
        countries = sold.groupby("country")["amount"].sum().sort_values(ascending=False)
        info["top_country"] = (countries.index[0], float(countries.iloc[0]) / revenue)
        line = sold.sort_values("amount", ascending=False).iloc[0]
        info["top_line"] = (int(line["quantity"]), line["description"], float(line["price"]),
                            float(line["amount"]))
    if not refunds.empty:
        by_invoice = (-refunds.groupby("invoice")["amount"].sum()).sort_values(ascending=False)
        info["top_cancel"] = (by_invoice.index[0], float(by_invoice.iloc[0]))
    return info


def build_facts(day, row, daily, info, status, reasons, notices):
    revenue_ex = typical_value(daily["revenue_ex_top"], day)
    orders = typical_value(daily["orders"], day)
    cancelled = typical_value(daily["cancelled_value"], day)
    facts = [
        f"Date: {day.date()} ({day:%A})",
        f"Status: {status}" + (f" ({'; '.join(reasons)})" if reasons else ""),
        f"Revenue: {money(row['revenue'])}",
        "Revenue without the largest invoice: "
        + compare(row["revenue_ex_top"], revenue_ex, money),
        "Orders: " + compare(row["orders"], orders, lambda v: f"{v:,.0f}"),
        "Cancelled value: " + compare(row["cancelled_value"], cancelled, money),
    ]
    if info["top_invoice"]:
        invoice, country, amount, share = info["top_invoice"]
        facts.append(f"Largest invoice: {invoice} from {country}, {money(amount)}, "
                     f"{100 * share:.0f}% of the day's revenue")
        facts.append(f"Top country: {info['top_country'][0]}, "
                     f"{100 * info['top_country'][1]:.0f}% of revenue")
        quantity, description, price, amount = info["top_line"]
        facts.append(f"Largest product line: {quantity:,} x {description} = {money(amount)}")
    if info["top_cancel"]:
        facts.append(f"Largest cancellation: {info['top_cancel'][0]}, {money(info['top_cancel'][1])}")
    facts += [f"Notice: {n}" for n in notices]
    return facts


def template_summary(day, row, facts):
    parts = [f"On {day.date()}, revenue was {money(row['revenue'])} from {row['orders']:,.0f} orders."]
    parts += [f"{f.split(': ', 1)[1]}." for f in facts if f.startswith("Notice: ")]
    mentioned = any("cancellation" in f.lower() for f in facts if f.startswith("Notice: "))
    if row["cancelled_value"] > 0 and not mentioned:
        parts.append(f"Cancelled value was {money(row['cancelled_value'])}.")
    parts.append("The cause is not known from this data.")
    return " ".join(parts)


def ai_summary(facts):
    """Returns (text, reason). text is None when the AI could not be used."""
    if not os.getenv("GEMINI_API_KEY"):
        return None, "no GEMINI_API_KEY"
    prompt = ("You write a short daily sales note for a manager.\n"
              "Use ONLY the facts below. Rules:\n"
              "- 3 or 4 sentences, plain language.\n"
              "- Copy numbers exactly as written in the facts. Do not calculate new numbers, "
              "round differently, or use any number that is not listed.\n"
              "- Do not guess causes. If the facts do not explain something, say the cause is not known.\n"
              "- No advice and no predictions.\n"
              "- Write the date the way it appears in the facts.\n\nFacts:\n" + "\n".join(facts))
    try:
        client = genai.Client()
        model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
        text = (client.interactions.create(model=model, input=prompt).output_text or "").strip()
    except Exception as error:
        return None, f"AI request failed: {str(error)[:100]}"
    if not text:
        return None, "AI returned no text"
    unknown = numbers_in(text) - numbers_in("\n".join(facts))
    if unknown:
        return None, f"AI used numbers that are not in the facts: {sorted(unknown)}"
    return text, ""


def build_report(day, row, daily, facts, summary, how, info, notices, status, reasons):
    revenue_ex = typical_value(daily["revenue_ex_top"], day)
    orders = typical_value(daily["orders"], day)
    cancelled = typical_value(daily["cancelled_value"], day)

    def line(name, value, typical, formatter):
        if typical is None:
            return f"| {name} | {formatter(value)} | n/a | n/a |"
        change = f"{100 * (value - typical) / typical:+.0f}%" if typical else "n/a"
        return f"| {name} | {formatter(value)} | {formatter(typical)} | {change} |"

    out = [f"# Daily KPI report: {day.date()} ({day:%A})", "",
           f"**Status: {status}**" + (f" ({'; '.join(reasons)})" if reasons else ""), "",
           "| Metric | Day | Typical* | Change |", "|---|---|---|---|",
           f"| Revenue | {money(row['revenue'])} | | |",
           line("Revenue without largest invoice", row["revenue_ex_top"], revenue_ex, money),
           line("Orders", row["orders"], orders, lambda v: f"{v:,.0f}"),
           line("Cancelled value", row["cancelled_value"], cancelled, money), ""]
    if notices:
        out += ["## Notices"] + [f"- {n}" for n in notices] + [""]
    out += [f"## Summary ({how})", "", summary, "", "## What drove the day", ""]
    out += [f"- {f}" for f in facts if f.split(":")[0] in
            ("Largest invoice", "Top country", "Largest product line", "Largest cancellation")]
    out += ["", "*Typical = median of the same weekday in the previous 8 weeks.",
            f"Alert rule: revenue without the largest invoice is at least {RULE_Z:g} normal spreads "
            f"and {RULE_CHANGE:.0%} away from typical, or cancelled value is unusually high.",
            "This rule catches extreme days, not moderate changes. See reports/monitor_tuning.csv."]
    return "\n".join(out) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", help="day to report on, like 2011-01-18")
    args = parser.parse_args(argv)
    load_dotenv(ROOT / ".env")

    con = duckdb.connect(str(fa.DB), read_only=True)
    daily = con.execute(DAILY).df()
    daily["day"] = pd.to_datetime(daily["day"])
    daily = daily.set_index("day")
    complete = daily.iloc[:-1]  # the final day of the data is incomplete

    if args.date:
        day = pd.Timestamp(args.date)
        if day == daily.index[-1]:
            raise SystemExit("The last day in the data is incomplete. Choose an earlier date.")
        if day not in complete.index:
            raise SystemExit(f"No sales found on {args.date}. Try a weekday inside the data range.")
    else:
        day = complete.index[-1]
    row = complete.loc[day]

    reasons, notices = [], []
    direction = flag_direction(complete["revenue_ex_top"], "revenue_ex_top", day)
    if direction:
        reasons.append(f"revenue without the largest invoice is unusually {direction}")
    if flag_direction(complete["cancelled_value"], "cancelled_value", day):
        reasons.append("cancelled value is unusually high")
    status = "ALERT" if reasons else "NORMAL"

    info = get_details(con, day)
    con.close()
    if info["top_invoice"] and info["top_invoice"][3] >= LARGE_INVOICE_SHARE:
        invoice, country, amount, share = info["top_invoice"]
        notices.append(f"One invoice ({invoice}, {money(amount)}) is {100 * share:.0f}% of the day's revenue")
    if info["top_cancel"] and info["top_cancel"][1] >= LARGE_CANCELLATION:
        notices.append(f"Large cancellation {info['top_cancel'][0]} of {money(info['top_cancel'][1])}")

    facts = build_facts(day, row, complete, info, status, reasons, notices)
    summary, problem = ai_summary(facts)
    if summary:
        how = "AI-written, every number checked against the facts"
    else:
        summary = template_summary(day, row, facts)
        how = f"template, because: {problem}"

    report = build_report(day, row, complete, facts, summary, how, info, notices, status, reasons)
    REPORTS.mkdir(exist_ok=True)
    path = REPORTS / f"daily_report_{day.date()}.md"
    path.write_text(report, encoding="utf-8")
    print(report)
    print(f"Saved to {path}")


if __name__ == "__main__":
    main()