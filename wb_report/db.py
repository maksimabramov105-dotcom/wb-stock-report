"""Схема SQLite и загрузка JSON-выгрузок."""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    srid             TEXT PRIMARY KEY,
    order_dt         TEXT NOT NULL,
    supplier_article TEXT NOT NULL,
    warehouse_name   TEXT NOT NULL,
    region_name      TEXT,
    total_price      REAL NOT NULL,
    discount_percent REAL NOT NULL,
    price_with_disc  REAL NOT NULL,
    is_cancel        INTEGER NOT NULL CHECK (is_cancel IN (0, 1))
);

CREATE TABLE IF NOT EXISTS sales (
    sale_id          TEXT PRIMARY KEY,
    kind             TEXT NOT NULL CHECK (kind IN ('S', 'R')),
    srid             TEXT NOT NULL REFERENCES orders (srid),
    sale_dt          TEXT NOT NULL,
    supplier_article TEXT NOT NULL,
    warehouse_name   TEXT NOT NULL,
    price_with_disc  REAL NOT NULL,
    for_pay          REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS stocks (
    snapshot_date    TEXT NOT NULL,
    supplier_article TEXT NOT NULL,
    warehouse_name   TEXT NOT NULL,
    quantity         INTEGER NOT NULL CHECK (quantity >= 0),
    PRIMARY KEY (snapshot_date, supplier_article, warehouse_name)
);

CREATE INDEX IF NOT EXISTS idx_orders_article ON orders (supplier_article);
CREATE INDEX IF NOT EXISTS idx_sales_article ON sales (supplier_article);
"""


@dataclass
class LoadStats:
    """Сколько строк загружено и что отброшено при загрузке."""

    inserted: dict[str, int] = field(default_factory=dict)
    duplicates: dict[str, list[str]] = field(default_factory=dict)
    conflicts: dict[str, list[str]] = field(default_factory=dict)
    rejected: dict[str, list[str]] = field(default_factory=dict)


def connect(path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    return conn


def _read(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise ValueError(f"{path.name}: ожидался JSON-массив")
    return data


def _clean_str(value) -> str:
    return value.strip() if isinstance(value, str) else value


def _upsert(conn, table, key_col, key, row: dict, stats: LoadStats, seen: dict) -> None:
    """Вставляет строку. Полный дубль по ключу пропускает, конфликт логирует.

    Повторная загрузка того же файла заменяет строку (INSERT OR REPLACE),
    поэтому повторный запуск скрипта не плодит записи.
    """
    if key in seen:
        if seen[key] == row:
            stats.duplicates.setdefault(table, []).append(key)
        else:
            stats.conflicts.setdefault(table, []).append(key)
            log.warning("%s: разные данные у одного ключа %s, оставляю первую запись", table, key)
        return
    seen[key] = row
    cols = ", ".join(row)
    marks = ", ".join("?" for _ in row)
    conn.execute(f"INSERT OR REPLACE INTO {table} ({cols}) VALUES ({marks})", list(row.values()))
    stats.inserted[table] = stats.inserted.get(table, 0) + 1


def load_all(conn: sqlite3.Connection, data_dir: Path, snapshot: date | None = None) -> LoadStats:
    stats = LoadStats()
    snapshot_date = (snapshot or date.today()).isoformat()

    with conn:
        seen: dict = {}
        for r in _read(data_dir / "orders.json"):
            row = {
                "srid": _clean_str(r["srid"]),
                "order_dt": r["date"],
                "supplier_article": _clean_str(r["supplierArticle"]),
                "warehouse_name": _clean_str(r["warehouseName"]),
                "region_name": _clean_str(r.get("regionName")),
                "total_price": r["totalPrice"],
                "discount_percent": r["discountPercent"],
                "price_with_disc": r["priceWithDisc"],
                "is_cancel": int(bool(r["isCancel"])),
            }
            _upsert(conn, "orders", "srid", row["srid"], row, stats, seen)

        seen = {}
        for r in _read(data_dir / "sales.json"):
            sale_id = _clean_str(r["saleID"])
            kind = sale_id[:1].upper()
            if kind not in ("S", "R"):
                stats.rejected.setdefault("sales", []).append(sale_id)
                continue
            row = {
                "sale_id": sale_id,
                "kind": kind,
                "srid": _clean_str(r["srid"]),
                "sale_dt": r["date"],
                "supplier_article": _clean_str(r["supplierArticle"]),
                "warehouse_name": _clean_str(r["warehouseName"]),
                "price_with_disc": r["priceWithDisc"],
                "for_pay": r["forPay"],
            }
            _upsert(conn, "sales", "sale_id", sale_id, row, stats, seen)

        # Остатки — снимок на дату: перезаписываем снимок целиком.
        conn.execute("DELETE FROM stocks WHERE snapshot_date = ?", (snapshot_date,))
        seen = {}
        for r in _read(data_dir / "stocks.json"):
            key = (_clean_str(r["supplierArticle"]), _clean_str(r["warehouseName"]))
            qty = r["quantity"]
            if not isinstance(qty, int) or qty < 0:
                stats.rejected.setdefault("stocks", []).append(f"{key}: {qty!r}")
                continue
            row = {
                "snapshot_date": snapshot_date,
                "supplier_article": key[0],
                "warehouse_name": key[1],
                "quantity": qty,
            }
            _upsert(conn, "stocks", "key", key, row, stats, seen)

    for table, keys in stats.duplicates.items():
        log.info("%s: пропущено полных дублей: %d (%s)", table, len(keys), ", ".join(map(str, keys)))
    return stats
