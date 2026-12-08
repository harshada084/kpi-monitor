import duckdb

con = duckdb.connect("db/retail.duckdb", read_only=True)
print(con.sql("""
    SELECT invoice, stock_code, description, quantity, price,
           ROUND(quantity * price, 2) AS amount, invoice_date
    FROM sales
    WHERE CAST(invoice_date AS DATE) = '2011-12-09'
    ORDER BY ABS(quantity * price) DESC
    LIMIT 5
"""))