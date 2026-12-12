"""Thread-safe SQLite store for PayGate.to orders and idempotent payment tracking."""

from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class OrderRecord:
    """Persisted order state."""

    order_id: str
    status: str
    amount: str
    currency: str
    expected_usd: str
    exchange_rate: str
    provider: str | None
    customer_email: str
    address_in: str
    polygon_address_in: str
    ipn_token: str
    payment_url: str
    txids: list[str] = field(default_factory=list)
    payments: list[dict[str, Any]] = field(default_factory=list)
    created_at: str = field(default_factory=_utc_now_iso)
    updated_at: str = field(default_factory=_utc_now_iso)


class OrderStore:
    """SQLite-backed storage for orders and callback payment history."""

    def __init__(self, db_path: str = "orders.db") -> None:
        self._db_path = db_path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS orders (
                    order_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    amount TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    expected_usd TEXT NOT NULL,
                    exchange_rate TEXT NOT NULL,
                    provider TEXT,
                    customer_email TEXT NOT NULL,
                    address_in TEXT NOT NULL,
                    polygon_address_in TEXT NOT NULL,
                    ipn_token TEXT NOT NULL,
                    payment_url TEXT NOT NULL,
                    txids_json TEXT NOT NULL,
                    payments_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def save(self, order: OrderRecord) -> OrderRecord:
        """Insert or update an order record."""
        order.updated_at = _utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO orders (
                    order_id, status, amount, currency, expected_usd, exchange_rate,
                    provider, customer_email, address_in, polygon_address_in,
                    ipn_token, payment_url, txids_json, payments_json,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(order_id) DO UPDATE SET
                    status = excluded.status,
                    expected_usd = excluded.expected_usd,
                    exchange_rate = excluded.exchange_rate,
                    provider = excluded.provider,
                    address_in = excluded.address_in,
                    polygon_address_in = excluded.polygon_address_in,
                    ipn_token = excluded.ipn_token,
                    payment_url = excluded.payment_url,
                    txids_json = excluded.txids_json,
                    payments_json = excluded.payments_json,
                    updated_at = excluded.updated_at
                """,
                (
                    order.order_id,
                    order.status,
                    order.amount,
                    order.currency,
                    order.expected_usd,
                    order.exchange_rate,
                    order.provider,
                    order.customer_email,
                    order.address_in,
                    order.polygon_address_in,
                    order.ipn_token,
                    order.payment_url,
                    json.dumps(order.txids),
                    json.dumps(order.payments),
                    order.created_at,
                    order.updated_at,
                ),
            )
            self._conn.commit()
        return order

    def get(self, order_id: str) -> OrderRecord | None:
        """Fetch an order by ID, or None if not found."""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM orders WHERE order_id = ?", (order_id,)
            ).fetchone()
        if row is None:
            return None
        return OrderRecord(
            order_id=row["order_id"],
            status=row["status"],
            amount=row["amount"],
            currency=row["currency"],
            expected_usd=row["expected_usd"],
            exchange_rate=row["exchange_rate"],
            provider=row["provider"],
            customer_email=row["customer_email"],
            address_in=row["address_in"],
            polygon_address_in=row["polygon_address_in"],
            ipn_token=row["ipn_token"],
            payment_url=row["payment_url"],
            txids=json.loads(row["txids_json"]),
            payments=json.loads(row["payments_json"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )
