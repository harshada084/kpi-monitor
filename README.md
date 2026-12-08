# Automated KPI Monitor

Checks daily sales, flags unusual days, explains what drove them and writes a short report. The AI only writes the wording: every number is calculated by SQL and Python, and any AI summary containing a number that was not calculated is rejected.

![Daily report](docs/report.png)

## Business question
Did sales change unusually yesterday, and what might explain it?

## Data
[Online Retail II](https://archive.ics.uci.edu/dataset/502/online+retail+ii) (UCI Machine Learning Repository, Daqing Chen, DOI 10.24432/C5CG6D, CC BY 4.0): transactions of a UK online gift-ware retailer, Dec 2009 to Dec 2011. Many customers are wholesalers.

| Check | Result |
|---|---|
| Source rows | 1,067,371 |
| Overlapping rows between the two yearly sheets (removed, counts matched) | 22,523 |
| Rows loaded | 1,044,848 (19,165 cancellation rows) |
| Days with data / days monitored | 604 / 603 (the final day, 9 Dec 2011, is incomplete) |

Postage, fees and zero-price lines are excluded from the daily KPIs.

## How it works
| Script | What it does |
|---|---|
| `prepare_data.py` | Loads both sheets, removes the overlap, builds daily revenue, orders, units, average order value and cancelled value |
| `find_anomalies.py` | Compares each day with the same weekday in the previous 8 weeks (median and median absolute deviation) |
| `explain_days.py` | Shows what drove the biggest flagged days (largest invoice, product line, country, cancellation) |
| `evaluate_monitor.py` | Tests rules by changing the numbers on 30 days and counting how many the rule catches |
| `daily_report.py` | Writes a report for any day, with a checked AI summary |

**Tools:** Python, SQL (DuckDB), pandas, Gemini API

## What I found
- My first version flagged **225 flags on 173 of 603 days (29%)**, far too many.
- The largest cases were single orders that were cancelled. On 18 Jan 2011, invoice 541431 (74,215 jars, £77,184) was 82% of the day's revenue and was cancelled in full by C541433. On 9 Dec 2011, invoice 581483 (£168,470) was cancelled 12 minutes later.
- On 5 of the 12 biggest days, one invoice was 45% or more of revenue. 10 of the 12 fell between September and November, and several featured Christmas items.

## Testing the monitor
I multiplied one metric on 30 random days and counted how many the rule caught (days it already flagged are excluded).

| Rule | Flags per 100 days | Drop 60% | Drop 80% | Rise 50% | Rise 100% | Rise 200% |
|---|---|---|---|---|---|---|
| A: revenue | 9.6 | 8/27 | 15/27 | 3/27 | 9/27 | 22/27 |
| B: revenue, stricter | 5.8 | 5/28 | 6/28 | 1/28 | 8/28 | 18/28 |
| C: revenue minus largest invoice | 9.8 | 12/26 | 15/26 | 5/26 | 9/26 | 23/26 |
| **D: revenue minus largest invoice, stricter** | **5.0** | 4/30 | 12/30 | 5/30 | 12/30 | 23/30 |

I chose rule D: about one alert every 20 days. It catches 4 in 10 doubled-revenue days and about 3 in 4 tripled days, but misses most moderate changes. It is an **extreme-day detector**.

## Example reports
- **18 Jan 2011: ALERT** (high cancellations). Revenue without the largest invoice was £17,211 against a typical £49,597 (-65%), which rule D did **not** flag. This shows its limits.
- **20 Sep 2011: ALERT**. Revenue without the largest invoice was £76,724 against £22,521 typical (+241%), while orders rose only 37%, so orders were much larger than usual. The cause is not known from this data.

## Limitations
- The rule was tuned and tested on the same data, so real performance is probably lower
- The changed days are simple artificial cases
- The baseline lags seasonal peaks and holiday periods, so some flags are the normal autumn rise
- The AI summary check covers numbers only. It does not check claims, so read summaries before sharing
- One UK retailer, 2009-2011 data
- Large invoices can dominate a day, so I also report revenue without the largest invoice

## Run (Windows)
Put `online_retail_II.xlsx` in `data/raw/` and create a `.env` file with `GEMINI_API_KEY=your_key`.
```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python src/prepare_data.py
python src/find_anomalies.py
python src/explain_days.py
python src/evaluate_monitor.py
python src/daily_report.py --date 2011-01-18
```
Without a key, the report uses a plain template summary.
