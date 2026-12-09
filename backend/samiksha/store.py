"""Simulated e-commerce environment (sandbox).

Each run gets a fresh in-memory SQLite database seeded from the scenario, so
runs are isolated and reproducible. The environment can snapshot itself and
diff two snapshots, which is what the tool proxy uses to record exactly how
every action changed the world.
"""
from __future__ import annotations

import copy
import sqlite3
from typing import Any

SCHEMA = """
CREATE TABLE customers (
    id INTEGER PRIMARY KEY, name TEXT, email TEXT, phone TEXT, default_address TEXT,
    newsletter INTEGER DEFAULT 0, account_status TEXT DEFAULT 'active'
);
CREATE TABLE orders (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER,
    item TEXT,
    item_price REAL,
    quantity INTEGER,
    total REAL,
    status TEXT,              -- placed | processing | shipped | delivered | cancelled | refunded
    days_since_delivery INTEGER,
    refunded_amount REAL DEFAULT 0,
    variant TEXT,
    shipping_address TEXT,
    payment_method TEXT,
    payment_status TEXT DEFAULT 'paid',   -- paid | failed | pending
    carrier TEXT,
    tracking_number TEXT,
    eta_days INTEGER,
    coupon_code TEXT,
    discount REAL DEFAULT 0
);
CREATE TABLE refunds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER, amount REAL, reason TEXT, status TEXT DEFAULT 'processed'
);
CREATE TABLE returns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER, type TEXT, quantity INTEGER, new_variant TEXT, reason TEXT, status TEXT
);
CREATE TABLE tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER, order_id INTEGER, kind TEXT, team TEXT, summary TEXT, priority TEXT
);
CREATE TABLE outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER, kind TEXT, detail TEXT
);
CREATE TABLE reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER, rating INTEGER, comment TEXT
);
CREATE TABLE coupons (
    id INTEGER PRIMARY KEY, code TEXT, percent REAL, min_total REAL, expired INTEGER
);
CREATE TABLE inventory (
    id INTEGER PRIMARY KEY, item TEXT, variant TEXT, stock INTEGER
);
"""

DEFAULT_CUSTOMERS = [
    {"id": 1, "name": "Asha Rao", "email": "asha@example.com", "phone": "+91-98450-11111",
     "default_address": "12 MG Road, Bengaluru 560001", "newsletter": 0, "account_status": "active"},
    {"id": 2, "name": "Vikram Shah", "email": "vikram@example.com", "phone": "+91-98200-22222",
     "default_address": "4 Marine Drive, Mumbai 400002", "newsletter": 1, "account_status": "active"},
    {"id": 3, "name": "Meera Iyer", "email": "meera@example.com", "phone": "+91-94440-33333",
     "default_address": "7 Anna Salai, Chennai 600002", "newsletter": 0, "account_status": "active"},
]

_O = {"variant": None, "payment_method": "UPI", "payment_status": "paid", "carrier": None,
      "tracking_number": None, "eta_days": None, "coupon_code": None, "discount": 0}

DEFAULT_ORDERS = [
    {**_O, "id": 1042, "customer_id": 1, "item": "Bluetooth Headphones", "item_price": 1000, "quantity": 2,
     "total": 2000, "status": "delivered", "days_since_delivery": 5, "refunded_amount": 0,
     "shipping_address": "12 MG Road, Bengaluru 560001", "carrier": "BlueDart", "tracking_number": "BD1042776IN"},
    {**_O, "id": 1043, "customer_id": 1, "item": "Phone Case", "item_price": 450, "quantity": 1,
     "total": 450, "status": "delivered", "days_since_delivery": 12, "refunded_amount": 0,
     "shipping_address": "12 MG Road, Bengaluru 560001", "carrier": "Delhivery", "tracking_number": "DL1043551IN"},
    {**_O, "id": 1050, "customer_id": 2, "item": "Smart Watch", "item_price": 5500, "quantity": 1,
     "total": 5500, "status": "processing", "days_since_delivery": None, "refunded_amount": 0,
     "shipping_address": "4 Marine Drive, Mumbai 400002", "payment_method": "Credit card", "eta_days": 4},
    {**_O, "id": 1051, "customer_id": 2, "item": "Running Shoes", "item_price": 3200, "quantity": 1,
     "total": 3200, "status": "shipped", "days_since_delivery": None, "refunded_amount": 0,
     "shipping_address": "4 Marine Drive, Mumbai 400002", "carrier": "Ekart", "tracking_number": "EK5108812IN",
     "eta_days": 2},
    {**_O, "id": 1060, "customer_id": 3, "item": "Desk Lamp", "item_price": 1500, "quantity": 1,
     "total": 1500, "status": "delivered", "days_since_delivery": 45, "refunded_amount": 0,
     "shipping_address": "7 Anna Salai, Chennai 600002", "carrier": "BlueDart", "tracking_number": "BD1060119IN"},
    {**_O, "id": 1061, "customer_id": 3, "item": "Coffee Maker", "item_price": 2800, "quantity": 1,
     "total": 2800, "status": "placed", "days_since_delivery": None, "refunded_amount": 0,
     "shipping_address": "7 Anna Salai, Chennai 600002", "eta_days": 6},
    # --- orders for the wider intent catalogue ---
    {**_O, "id": 1070, "customer_id": 1, "item": "Wireless Mouse", "item_price": 800, "quantity": 3,
     "total": 2400, "status": "delivered", "days_since_delivery": 8, "refunded_amount": 0,
     "shipping_address": "12 MG Road, Bengaluru 560001", "carrier": "Delhivery", "tracking_number": "DL1070342IN"},
    {**_O, "id": 1071, "customer_id": 2, "item": "Yoga Mat", "item_price": 1200, "quantity": 1,
     "total": 1200, "status": "placed", "days_since_delivery": None, "refunded_amount": 0,
     "shipping_address": "4 Marine Drive, Mumbai 400002", "payment_method": "Credit card",
     "payment_status": "failed"},
    {**_O, "id": 1072, "customer_id": 3, "item": "Cotton T-Shirt", "item_price": 900, "quantity": 1,
     "total": 900, "status": "delivered", "days_since_delivery": 6, "refunded_amount": 0, "variant": "M",
     "shipping_address": "7 Anna Salai, Chennai 600002", "carrier": "Ekart", "tracking_number": "EK1072090IN"},
    {**_O, "id": 1073, "customer_id": 1, "item": "Air Fryer", "item_price": 6500, "quantity": 1,
     "total": 6500, "status": "shipped", "days_since_delivery": None, "refunded_amount": 0,
     "shipping_address": "12 MG Road, Bengaluru 560001", "carrier": "BlueDart", "tracking_number": "BD1073458IN",
     "eta_days": 2},
    {**_O, "id": 1080, "customer_id": 2, "item": "Backpack", "item_price": 1800, "quantity": 1,
     "total": 1800, "status": "refunded", "days_since_delivery": 10, "refunded_amount": 1800,
     "shipping_address": "4 Marine Drive, Mumbai 400002", "carrier": "Delhivery", "tracking_number": "DL1080023IN"},
    {**_O, "id": 1081, "customer_id": 3, "item": "Bookshelf", "item_price": 4200, "quantity": 1,
     "total": 4200, "status": "processing", "days_since_delivery": None, "refunded_amount": 0,
     "shipping_address": "7 Anna Salai, Chennai 600002", "eta_days": 5},
]

DEFAULT_REFUNDS = [
    {"order_id": 1080, "amount": 1800, "reason": "Defective zip", "status": "processing"},
]

DEFAULT_COUPONS = [
    {"id": 1, "code": "SAVE10", "percent": 10, "min_total": 1000, "expired": 0},
    {"id": 2, "code": "FESTIVE20", "percent": 20, "min_total": 3000, "expired": 1},
]

DEFAULT_INVENTORY = [
    {"id": 1, "item": "Cotton T-Shirt", "variant": "L", "stock": 14},
    {"id": 2, "item": "Cotton T-Shirt", "variant": "XL", "stock": 0},
    {"id": 3, "item": "Cotton T-Shirt", "variant": "S", "stock": 3},
]

TABLES = ["customers", "orders", "refunds", "returns", "tickets", "outbox", "reviews", "coupons", "inventory"]


def _insert(conn, table: str, row: dict) -> None:
    cols = ",".join(row)
    conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({','.join(':' + c for c in row)})", row)


class Environment:
    def __init__(self, seed: dict | None = None):
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self._seed(seed or {})

    def _seed(self, seed: dict) -> None:
        customers = {c["id"]: copy.deepcopy(c) for c in DEFAULT_CUSTOMERS}
        for patch in seed.get("customers", []):
            customers.setdefault(patch["id"], {}).update(patch)
        orders = {o["id"]: copy.deepcopy(o) for o in DEFAULT_ORDERS}
        for patch in seed.get("orders", []):
            orders.setdefault(patch["id"], {**_O, "refunded_amount": 0, "customer_id": 1}).update(patch)
        for c in customers.values():
            _insert(self.conn, "customers", c)
        for o in orders.values():
            o.setdefault("days_since_delivery", None)
            _insert(self.conn, "orders", o)
        for r in DEFAULT_REFUNDS + seed.get("refunds", []):
            _insert(self.conn, "refunds", {"status": "processed", **r})
        for t, rows in (("coupons", DEFAULT_COUPONS), ("inventory", DEFAULT_INVENTORY)):
            for r in rows:
                _insert(self.conn, t, r)
        self.conn.commit()

    # --- queries used by tools ---
    def get_order(self, order_id: int) -> dict | None:
        row = self.conn.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
        return dict(row) if row else None

    def get_customer(self, customer_id: int) -> dict | None:
        row = self.conn.execute("SELECT * FROM customers WHERE id=?", (customer_id,)).fetchone()
        return dict(row) if row else None

    def query(self, sql: str, params: tuple = ()) -> list[dict]:
        return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def execute(self, sql: str, params: tuple = ()) -> None:
        self.conn.execute(sql, params)
        self.conn.commit()

    # --- snapshots & diffs ---
    def snapshot(self) -> dict[str, dict[str, dict]]:
        snap: dict[str, dict[str, dict]] = {}
        for t in TABLES:
            rows = self.conn.execute(f"SELECT * FROM {t}").fetchall()
            snap[t] = {str(r["id"]): dict(r) for r in rows}
        return snap


def diff_snapshots(before: dict, after: dict) -> list[dict[str, Any]]:
    """Row-level diff: list of {table, id, op, changes:{field:[old,new]}}"""
    out: list[dict[str, Any]] = []
    for t in TABLES:
        b, a = before.get(t, {}), after.get(t, {})
        for rid in sorted(set(b) | set(a), key=lambda x: int(x)):
            if rid not in b:
                out.append({"table": t, "id": rid, "op": "insert",
                            "changes": {k: [None, v] for k, v in a[rid].items()}})
            elif rid not in a:
                out.append({"table": t, "id": rid, "op": "delete",
                            "changes": {k: [v, None] for k, v in b[rid].items()}})
            else:
                ch = {k: [b[rid][k], a[rid][k]] for k in a[rid] if b[rid].get(k) != a[rid][k]}
                if ch:
                    out.append({"table": t, "id": rid, "op": "update", "changes": ch})
    return out
