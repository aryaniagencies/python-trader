#!/usr/bin/env python3
"""Turn the trade log into a CSV you can open in Excel.   python3 tools/tradelog_to_csv.py data/trades.jsonl > trades.csv"""
import csv, json, sys

COLUMNS = ["time", "event", "account", "tradingsymbol", "side", "quantity", "order_type", "product", "price",
           "trigger_price", "state", "order_ids", "order_id", "status", "filled", "new_quantity", "average_price",
           "from_product", "to_product", "tag", "message"]
out = csv.writer(sys.stdout)
out.writerow(COLUMNS)
for line in open(sys.argv[1]):
    if line.strip():
        row = json.loads(line)
        out.writerow([",".join(v) if isinstance(v, list) else row.get(c, "") for c in COLUMNS for v in [row.get(c, "")]])
