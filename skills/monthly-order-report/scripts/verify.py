"""Independent recomputation; nonzero exit means no verified completion."""
from decimal import Decimal
import json
from pathlib import Path

report = json.loads(Path("report.json").read_text())
source = Path(report["source"]).resolve()
if not source.is_relative_to(Path("evidence").resolve()):
    raise ValueError("Report source must be recorded evidence")
value = json.loads(source.read_text())
while isinstance(value, dict) and value.get("ok") is True and "data" in value:
    value = value["data"]
rows = value["orders"]
expected = {currency: sum((Decimal(str(row["total"])) for row in rows if row["currency"] == currency), Decimal(0))
            for currency in {row["currency"] for row in rows}}
if type(report["count"]) is not int or report["count"] != len(rows):
    raise ValueError("Order count mismatch")
if {key: Decimal(value) for key, value in report["totals"].items()} != expected:
    raise ValueError("Currency totals mismatch")
print("PASS: counts and per-currency totals match the source evidence")
