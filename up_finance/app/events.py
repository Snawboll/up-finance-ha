"""Announce new and changed transactions as Home Assistant events.

After each sync, every recent transaction that Home Assistant hasn't been told
about yet (or whose amount or status changed, e.g. HELD -> SETTLED) is fired as
an ``up_finance_transaction`` event. Automations and other integrations (such as
Household Shopping, which links supermarket payments to shops) listen for it.

What has been announced is kept in the ``announced`` table (see db.py), so a restart or a
re-fetched sync window never fires the same thing twice. Only the last few days
are considered, so the first run doesn't replay years of history.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
import logging
from typing import Callable, Optional
from zoneinfo import ZoneInfo

from .db import Database

log = logging.getLogger(__name__)

EVENT_TYPE = "up_finance_transaction"
LOOKBACK_DAYS = 3
MAX_PER_RUN = 200

def pending(db: Database, tz: ZoneInfo, today: Optional[date] = None) -> list[dict]:
    """Recent transactions not yet announced, or changed since, oldest first.

    Transfers between your own accounts (covers, top-ups) are left out: they
    aren't purchases.
    """
    today = today or datetime.now(tz).date()
    since = (today - timedelta(days=LOOKBACK_DAYS)).isoformat()
    conn = db.connect()
    try:
        names = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM categories")}
        rows = conn.execute(
            """SELECT f.id, f.created_at, f.settled_at, f.local_date, f.description, f.raw_text, f.message,
                      f.amount_cents, f.status, f.category, f.parent_category, f.kind, f.account_name,
                      f.covered_by, f.deep_link_url, a.status AS seen_status, a.amount_cents AS seen_amount
               FROM flows f LEFT JOIN announced a ON a.transaction_id = f.id
               WHERE f.local_date >= ? AND f.kind != 'transfer'
                 AND (a.transaction_id IS NULL OR a.status IS NOT f.status
                      OR a.amount_cents IS NOT f.amount_cents)
               ORDER BY f.created_at LIMIT ?""",
            (since, MAX_PER_RUN),
        ).fetchall()
    finally:
        conn.close()
    out = []
    for r in rows:
        out.append({
            "id": r["id"],
            "created_at": r["created_at"],
            "settled_at": r["settled_at"],
            "date": r["local_date"],
            "merchant": r["description"],
            "raw_text": r["raw_text"],
            "message": r["message"],
            "amount": round(r["amount_cents"] / 100, 2),
            "amount_cents": r["amount_cents"],
            "status": r["status"],
            "category": r["category"],
            "category_name": names.get(r["category"], (r["category"] or "").replace("-", " ").title()),
            "parent_category": r["parent_category"],
            "kind": r["kind"],
            "account": r["account_name"],
            "covered_by": r["covered_by"],
            "deep_link_url": r["deep_link_url"],
            "update": r["seen_status"] is not None or r["seen_amount"] is not None,
        })
    return out


def mark_announced(db: Database, event: dict) -> None:
    with db.writer() as conn:
        conn.execute(
            "INSERT INTO announced(transaction_id, status, amount_cents, announced_at) VALUES (?,?,?,?) "
            "ON CONFLICT(transaction_id) DO UPDATE SET status=excluded.status, "
            "amount_cents=excluded.amount_cents, announced_at=excluded.announced_at",
            (event["id"], event["status"], event["amount_cents"],
             datetime.now().astimezone().isoformat(timespec="seconds")),
        )


def announce(db: Database, tz: ZoneInfo, fire: Callable[[str, dict], bool],
             today: Optional[date] = None) -> int:
    """Fire one event per pending transaction. ``fire`` returns True on success;
    a failure stops the run and the rest are retried after the next sync."""
    sent = 0
    for event in pending(db, tz, today):
        payload = {k: v for k, v in event.items() if k != "amount_cents"}
        if not fire(EVENT_TYPE, payload):
            break
        mark_announced(db, event)
        sent += 1
    if sent:
        log.info("Announced %d transaction(s) to Home Assistant", sent)
    return sent
