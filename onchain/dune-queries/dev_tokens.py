import os
import requests
import csv
import io

API_KEY = os.environ["DUNE_API_KEY"]   # was hard-coded; rotate the old key
QUERY_ID = "7499586"
LIMIT = 1000
OUTPUT_FILE = "dune_magnet_dev.csv"

headers = {"x-dune-api-key": API_KEY}
all_rows = []
offset = 0
first = True

while True:
    print(f"Fetching offset {offset}...")
    url = f"https://api.dune.com/api/v1/query/{QUERY_ID}/results/csv"
    params = {"limit": LIMIT, "offset": offset}
    
    response = requests.get(url, headers=headers, params=params)
    content = response.text
    
    reader = csv.reader(io.StringIO(content))
    rows = list(reader)
    
    if first:
        all_rows.extend(rows)
        first = False
    else:
        all_rows.extend(rows[1:])  # skip header
    
    data_rows = len(rows) - 1  # exclude header
    print(f"Got {data_rows} rows")
    
    if data_rows < LIMIT:
        print(f"Done. Total rows: {len(all_rows) - 1}")
        break
    
    offset += LIMIT

with open(OUTPUT_FILE, "w", newline="", encoding="utf-8") as f:
    writer = csv.writer(f)
    writer.writerows(all_rows)

print(f"Saved to {OUTPUT_FILE}")