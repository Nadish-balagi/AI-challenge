"""Meridian business operations, owned by the MCP server (not the agent)."""

from datetime import date
import json
from pathlib import Path
import sqlite3
import time
import uuid
from pydantic import Field, model_validator

if __package__:
    from . import tools
else:
    import tools

OUTBOX = tools.PROJECT / "outbox"


class ListOrdersArgs(tools.Arguments):
    customer: str = Field(min_length=1, max_length=120)
    as_of: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    min_delay_days: int = Field(default=5, ge=0)
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=20, ge=1, le=25)

    @model_validator(mode="after")
    def valid_date(self):
        date.fromisoformat(self.as_of)
        return self


class DraftArgs(tools.Arguments):
    to: str = Field(min_length=1, max_length=254, pattern=r"^[^\r\n]+$")
    subject: str = Field(min_length=1, max_length=200, pattern=r"^[^\r\n]+$")
    body: str = Field(min_length=1, max_length=20000)


EXTRA_TOOLS = {
    "list_orders": (ListOrdersArgs, "List recorded orders for an exact customer name (case-insensitive). "
                    "Specify as_of YYYY-MM-DD and min_delay_days. Delay is days from required_date "
                    "to shipped_date if shipped by as_of, otherwise to as_of. Include only delay strictly "
                    "greater than the threshold; exclude cancelled orders and missing required dates. "
                    "This is an explicit database comparison, not live delivery tracking. "
                    "Follow next_offset until null to cover every match. Returns order IDs; use get_order "
                    "next to read their item SKUs. It does not guess customer aliases or recipient emails."),
    "draft_email": (DraftArgs, "Save a plain-text email draft to the local outbox; sends NOTHING. "
                    "Arguments are to, subject, body. If no recipient address is supplied, use the customer "
                    "name in to and explain in the body that an address is needed before sending. "
                    "Do not invent addresses, stock facts, or policy clauses. Include order references and "
                    "policy citations when applicable. Returns saved path and sent=false. "
                    "This tool cannot send, cancel orders, or contact any third-party system."),
}

class MeridianExecutor(tools.ToolExecutor):
    definitions = {**tools.DEFINITIONS, **EXTRA_TOOLS}

    def __init__(self, *args, outbox=OUTBOX, deadline=float("inf"), **kwargs):
        super().__init__(*args, **kwargs)
        self.outbox, self.deadline, self.extra_usage = Path(outbox), deadline, []

    def list_orders(self, customer, as_of, min_delay_days=5, offset=0, limit=20):
        connection = sqlite3.connect((self.data_dir / "orders.db").resolve().as_uri() + "?mode=ro", uri=True)
        try:
            connection.row_factory = sqlite3.Row
            query = """SELECT id, customer, status, required_date, shipped_date,
                CAST(julianday(CASE WHEN shipped_date IS NOT NULL AND shipped_date <= ?
                THEN shipped_date ELSE ? END) - julianday(required_date) AS INTEGER) AS delay_days
                FROM orders WHERE lower(customer) = lower(?) AND required_date IS NOT NULL
                AND status NOT IN ('Cancelled', 'Canceled')"""
            parameters = (as_of, as_of, customer, min_delay_days)
            total = connection.execute(f"SELECT count(*) FROM ({query}) WHERE delay_days > ?", parameters).fetchone()[0]
            rows = connection.execute(f"SELECT * FROM ({query}) WHERE delay_days > ? ORDER BY id LIMIT ? OFFSET ?",
                                      (*parameters, limit, offset)).fetchall()
            return {"orders": [dict(row) for row in rows], "total_matches": total,
                    "next_offset": offset + len(rows) if offset + len(rows) < total else None,
                    "as_of": as_of, "source": "orders.db", "customer_match": "exact, case-insensitive"}
        finally:
            connection.close()

    def draft_email(self, to, subject, body):
        if time.monotonic() >= self.deadline:
            raise tools.ToolError("TIMEOUT", "Deadline reached; draft was not started")
        folder = self.outbox / self.run_id
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"draft_{uuid.uuid4().hex}.json"
        with path.open("x", encoding="utf-8") as file:
            json.dump({"to": to, "subject": subject, "body": body, "sent": False}, file, indent=2, ensure_ascii=False)
        return {"path": str(path.resolve()), "sent": False,
                "recipient_requires_review": "@" not in to, "status": "local draft only"}

    def search_policies(self, query):
        if __package__:
            from . import rag
        else:
            import rag
        start = len(rag.CALL_LOG)
        try:
            return super().search_policies(query)
        finally:
            self.extra_usage.extend(row["usage"] for row in rag.CALL_LOG[start:])
