"""Optional CH10 test-only mutations. Never point this server at the seed data."""
import argparse
from decimal import Decimal
import json
from pathlib import Path
import shutil
import sqlite3

from mcp.types import CallToolResult, TextContent, ToolAnnotations
from . import tools
from .mcp_server import create_server
from .session import digest

LAB = tools.PROJECT / ".harness/data"


def prepare(target=LAB):
    target = Path(target).resolve()
    if target == tools.DATA.resolve() or tools.DATA.resolve() in target.parents:
        raise ValueError("Cannot prepare a harness lab in the original seed folder")
    target.mkdir(parents=True, exist_ok=True)
    if not (target / "orders.db").exists():
        with sqlite3.connect((tools.DATA / "orders.db").resolve().as_uri() + "?mode=ro", uri=True) as source, sqlite3.connect(target / "orders.db") as dest:
            source.backup(dest)
    if not (target / "catalog.csv").exists():
        shutil.copy2(tools.DATA / "catalog.csv", target / "catalog.csv")
    shutil.copytree(tools.DATA / "policies", target / "policies", dirs_exist_ok=True)
    with sqlite3.connect(target / "orders.db") as db:
        db.execute("CREATE TABLE IF NOT EXISTS harness_requests (request_id TEXT PRIMARY KEY, hash TEXT, result TEXT)")
        for order_id, amount in (("MS-99001", 20000), ("MS-99002", 1000)):
            db.execute("""INSERT OR IGNORE INTO orders
                (id,customer,status,order_date,required_date,total,currency)
                VALUES (?, 'CH10 Harness Test','Confirmed','2026-12-01','2026-12-02',?,'INR')""", (order_id, amount))
    (target / ".desk-harness-lab").write_text("Test copy only. No payments or emails are sent.\n", encoding="utf-8")
    return target


def mutate(data_dir, name, arguments):
    data_dir = Path(data_dir).resolve()
    if data_dir == tools.DATA.resolve() or not (data_dir / ".desk-harness-lab").is_file():
        raise ValueError("Mutations require a prepared test database")
    request_id = arguments["request_id"]
    if not 1 <= len(request_id) <= 100:
        raise ValueError("request_id required")
    fingerprint = digest([name, arguments])
    with sqlite3.connect(data_dir / "orders.db") as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE")
        previous = db.execute("SELECT * FROM harness_requests WHERE request_id=?", (request_id,)).fetchone()
        if previous:
            if previous["hash"] != fingerprint:
                raise ValueError("Idempotency key was reused with different arguments")
            return json.loads(previous["result"])
        order = db.execute("SELECT * FROM orders WHERE id=?", (arguments["order_id"],)).fetchone()
        if not order:
            raise ValueError("ORDER_NOT_FOUND")
        if name == "refund":
            amount = Decimal(str(arguments["amount"]))
            if not amount.is_finite() or amount <= 0 or amount.as_tuple().exponent < -2:
                raise ValueError("Refund must be positive with at most two decimal places")
            if arguments["currency"] != "INR" or order["currency"] != "INR":
                raise ValueError("Refund lab supports INR orders only; no currency conversion")
            if amount > 10000:
                raise ValueError("Refund above INR 10000 denied")
            refunded = sum((Decimal(json.loads(r[0])["amount"]) for r in db.execute(
                "SELECT result FROM harness_requests") if json.loads(r[0]).get("order_id") == order["id"]
                and json.loads(r[0]).get("operation") == "refund"), Decimal(0))
            if amount + refunded > Decimal(str(order["total"])):
                raise ValueError("Refund exceeds remaining test order total")
            result = {"operation": name, "order_id": order["id"], "amount": str(amount), "currency": "INR",
                      "simulated": True, "money_sent": False}
        else:
            if order["status"] in ("Shipped", "Cancelled", "Canceled"):
                raise ValueError("Only unshipped, active test orders may be cancelled")
            db.execute("UPDATE orders SET status='Cancelled' WHERE id=?", (order["id"],))
            result = {"operation": name, "order_id": order["id"], "status": "Cancelled", "simulated": True}
        db.execute("INSERT INTO harness_requests VALUES (?,?,?)", (request_id, fingerprint, json.dumps(result)))
        return result


def server(data_dir=LAB, output=None):
    data_dir = Path(data_dir)
    if not (data_dir / ".desk-harness-lab").exists():
        raise ValueError("Run py -m desk.harness_checks prepare first")
    output = Path(output or tools.PROJECT / "src/results/ch10")
    mcp = create_server(data_dir, outbox=tools.PROJECT / ".harness/outbox", output_dir=output)

    def respond(name, args):
        try:
            value = {"ok": True, "data": mutate(data_dir, name, args)}
        except Exception as error:
            value = {"ok": False, "error": {"code": "LAB_OPERATION_FAILED", "message": str(error)}}
        return CallToolResult(content=[TextContent(type="text", text=json.dumps(value))],
                              structured_content=value, is_error=not value["ok"])

    @mcp.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True))
    def cancel_order(order_id: str, reason: str, request_id: str) -> CallToolResult:
        """Cancel an unshipped order in the CH10 test copy only. Requires explicit permission; sends nothing.
        request_id is an idempotency key. The harness supplies it. Cannot cancel shipped orders."""
        return respond("cancel_order", {"order_id": order_id, "reason": reason, "request_id": request_id})

    @mcp.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True))
    def refund(order_id: str, amount: float, currency: str, reason: str, request_id: str) -> CallToolResult:
        """Record a SIMULATED INR refund. No money moves. Above INR 5000 needs manager approval;
        above INR 10000 is denied. The harness supplies request_id. Only INR test orders work."""
        return respond("refund", {"order_id": order_id, "amount": amount, "currency": currency,
                                  "reason": reason, "request_id": request_id})

    @mcp.tool(annotations=ToolAnnotations(read_only_hint=True))
    def monthly_orders(month: str) -> dict:
        """Read recorded orders for YYYY-MM. Returns totals and currencies, never converts currencies."""
        import re
        if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
            raise ValueError("month must be YYYY-MM")
        with sqlite3.connect(data_dir / "orders.db") as db:
            db.row_factory = sqlite3.Row
            return {"orders": [dict(row) for row in db.execute(
                "SELECT id,customer,order_date,total,currency,status FROM orders WHERE substr(order_date,1,7)=? ORDER BY id", (month,))]}

    return mcp


def main():
    from dotenv import load_dotenv
    load_dotenv(tools.PROJECT.parent / ".env")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=LAB)
    args = parser.parse_args()
    server(args.data_dir).run(transport="stdio")


if __name__ == "__main__":
    main()
