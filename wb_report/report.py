"""Расчёт недельного отчёта и зоны риска по остаткам. Основной расчёт — SQL."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

REPORT_SQL = """
WITH articles AS (
    SELECT supplier_article FROM orders
    UNION SELECT supplier_article FROM sales
),
o AS (
    SELECT supplier_article,
           COUNT(DISTINCT CASE WHEN is_cancel = 0 THEN srid END) AS orders_cnt,
           COUNT(DISTINCT CASE WHEN is_cancel = 1 THEN srid END) AS cancels_cnt
    FROM orders
    WHERE order_dt >= :date_from AND order_dt < :date_to
    GROUP BY supplier_article
),
s AS (
    SELECT supplier_article,
           COUNT(DISTINCT CASE WHEN kind = 'S' THEN sale_id END) AS buyouts_cnt,
           COUNT(DISTINCT CASE WHEN kind = 'R' THEN sale_id END) AS returns_cnt,
           SUM(for_pay) AS for_pay
    FROM sales
    WHERE sale_dt >= :date_from AND sale_dt < :date_to
    GROUP BY supplier_article
),
per_article AS (
    SELECT a.supplier_article,
           COALESCE(o.orders_cnt, 0)  AS orders_cnt,
           COALESCE(o.cancels_cnt, 0) AS cancels_cnt,
           COALESCE(s.buyouts_cnt, 0) AS buyouts_cnt,
           COALESCE(s.returns_cnt, 0) AS returns_cnt,
           ROUND(COALESCE(s.for_pay, 0), 2) AS for_pay
    FROM articles a
    LEFT JOIN o USING (supplier_article)
    LEFT JOIN s USING (supplier_article)
)
SELECT supplier_article, orders_cnt, cancels_cnt, buyouts_cnt, returns_cnt,
       CASE WHEN buyouts_cnt + returns_cnt > 0
            THEN ROUND(100.0 * buyouts_cnt / (buyouts_cnt + returns_cnt), 1) END AS buyout_pct,
       for_pay,
       0 AS is_total
FROM per_article
UNION ALL
SELECT 'Итого', SUM(orders_cnt), SUM(cancels_cnt), SUM(buyouts_cnt), SUM(returns_cnt),
       CASE WHEN SUM(buyouts_cnt) + SUM(returns_cnt) > 0
            THEN ROUND(100.0 * SUM(buyouts_cnt) / (SUM(buyouts_cnt) + SUM(returns_cnt)), 1) END,
       ROUND(SUM(for_pay), 2),
       1
FROM per_article
ORDER BY is_total, supplier_article
"""

STOCK_SQL = """
WITH st AS (
    SELECT supplier_article, SUM(quantity) AS stock
    FROM stocks
    WHERE snapshot_date = (SELECT MAX(snapshot_date) FROM stocks)
    GROUP BY supplier_article
),
o AS (
    SELECT supplier_article,
           COUNT(DISTINCT CASE WHEN is_cancel = 0 THEN srid END) AS orders_cnt
    FROM orders
    WHERE order_dt >= :date_from AND order_dt < :date_to
    GROUP BY supplier_article
)
SELECT st.supplier_article,
       st.stock,
       COALESCE(o.orders_cnt, 0) / :days AS avg_daily,
       CASE WHEN COALESCE(o.orders_cnt, 0) > 0
            THEN st.stock / (COALESCE(o.orders_cnt, 0) / :days) END AS days_left
FROM st
LEFT JOIN o USING (supplier_article)
ORDER BY days_left IS NULL, days_left, st.supplier_article
"""

REPORT_HEADER = [
    "Артикул",
    "Заказы, шт.",
    "Отмены, шт.",
    "Выкупы, шт.",
    "Возвраты, шт.",
    "Процент выкупа",
    "К перечислению, ₽",
]


@dataclass(frozen=True)
class Period:
    date_from: str  # включительно, ISO
    date_to: str  # не включительно, ISO
    days: int


DEFAULT_PERIOD = Period("2026-11-23", "2026-11-30", 7)


@dataclass(frozen=True)
class StockRow:
    article: str
    stock: int
    avg_daily: float
    days_left: float | None  # None — заказов не было, запас не ограничен


def weekly_report(conn: sqlite3.Connection, period: Period = DEFAULT_PERIOD) -> list[list]:
    params = {"date_from": period.date_from, "date_to": period.date_to}
    rows = conn.execute(REPORT_SQL, params).fetchall()
    return [list(r[:-1]) for r in rows]


def stock_forecast(conn: sqlite3.Connection, period: Period = DEFAULT_PERIOD) -> list[StockRow]:
    params = {"date_from": period.date_from, "date_to": period.date_to, "days": float(period.days)}
    return [StockRow(*r) for r in conn.execute(STOCK_SQL, params).fetchall()]


def risk_zone(rows: list[StockRow], threshold_days: float = 14) -> list[StockRow]:
    return [r for r in rows if r.days_left is not None and r.days_left < threshold_days]


def risk_message(rows: list[StockRow], threshold_days: float = 14) -> str:
    risky = risk_zone(rows, threshold_days)
    if not risky:
        return f"✅ Все артикулы с запасом не меньше {threshold_days:g} дней."
    lines = [f"⚠️ Зона риска: запас меньше {threshold_days:g} дней ({len(risky)} арт.)", ""]
    for r in risky:
        lines.append(f"{r.article} — остаток {r.stock} шт., запас {r.days_left:.1f} дн.")
    return "\n".join(lines)
