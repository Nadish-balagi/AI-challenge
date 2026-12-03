"""Run in /work inside the container; the input is a recorded MCP result."""
from decimal import Decimal
import json
from pathlib import Path
import sys

source = Path(sys.argv[1])
value = json.loads(source.read_text())
while isinstance(value, dict) and value.get("ok") is True and "data" in value:
    value = value["data"]
totals = {}
for row in value["orders"]:
    currency = row["currency"]
    totals[currency] = totals.get(currency, Decimal(0)) + Decimal(str(row["total"]))
report = {"source": source.as_posix(), "count": len(value["orders"]),
          "totals": {key: str(value) for key, value in sorted(totals.items())}}
Path("report.json").write_text(json.dumps(report, indent=2))
print(json.dumps(report))
