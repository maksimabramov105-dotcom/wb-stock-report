"""Сверка SQL-расчёта с независимым расчётом на чистом Python по исходным JSON.

Запуск: python -m unittest -v
"""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from wb_report import db, report

DATA = Path(__file__).resolve().parent.parent / "data"


def reference():
    """Эталон: считаем «в лоб», дедуплицируя по srid и saleID."""
    orders = {r["srid"]: r for r in json.loads((DATA / "orders.json").read_text("utf-8"))}
    sales = {r["saleID"]: r for r in json.loads((DATA / "sales.json").read_text("utf-8"))}
    stocks = json.loads((DATA / "stocks.json").read_text("utf-8"))

    m = defaultdict(lambda: {"o": 0, "c": 0, "s": 0, "r": 0, "pay": Decimal(0)})
    for r in orders.values():
        m[r["supplierArticle"]]["c" if r["isCancel"] else "o"] += 1
    for sid, r in sales.items():
        m[r["supplierArticle"]]["s" if sid.startswith("S") else "r"] += 1
        m[r["supplierArticle"]]["pay"] += Decimal(str(r["forPay"]))
    stock = defaultdict(int)
    for r in stocks:
        stock[r["supplierArticle"]] += r["quantity"]
    return m, stock


def pct(s, r):
    return float((Decimal(100 * s) / Decimal(s + r)).quantize(Decimal("0.1"), ROUND_HALF_UP))


class ReportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.conn = db.connect(Path(cls.tmp.name) / "t.sqlite3")
        cls.stats = db.load_all(cls.conn, DATA)

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()
        cls.tmp.cleanup()

    def test_duplicates_detected(self):
        self.assertEqual(len(self.stats.duplicates["orders"]), 4)
        self.assertEqual(len(self.stats.duplicates["sales"]), 3)
        self.assertEqual(self.stats.conflicts, {})

    def test_report_matches_reference(self):
        ref, _ = reference()
        rows = {r[0]: r for r in report.weekly_report(self.conn)}
        for art, v in ref.items():
            row = rows[art]
            self.assertEqual(row[1:5], [v["o"], v["c"], v["s"], v["r"]], art)
            self.assertEqual(row[5], pct(v["s"], v["r"]), art)
            self.assertAlmostEqual(row[6], float(v["pay"]), places=2, msg=art)

    def test_total_row(self):
        ref, _ = reference()
        total = report.weekly_report(self.conn)[-1]
        self.assertEqual(total[0], "Итого")
        s = sum(v["s"] for v in ref.values())
        r = sum(v["r"] for v in ref.values())
        self.assertEqual(total[1:5], [sum(v["o"] for v in ref.values()), sum(v["c"] for v in ref.values()), s, r])
        self.assertEqual(total[5], pct(s, r))
        self.assertAlmostEqual(total[6], float(sum(v["pay"] for v in ref.values())), places=2)

    def test_reload_is_idempotent(self):
        before = report.weekly_report(self.conn)
        db.load_all(self.conn, DATA)
        self.assertEqual(report.weekly_report(self.conn), before)
        counts = [self.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("orders", "sales", "stocks")]
        self.assertEqual(counts, [346, 141, 32])

    def test_risk_zone(self):
        ref, stock = reference()
        expected = sorted(
            ((art, stock[art], stock[art] / (v["o"] / 7)) for art, v in ref.items() if stock[art] / (v["o"] / 7) < 14),
            key=lambda x: x[2],
        )
        got = report.risk_zone(report.stock_forecast(self.conn))
        self.assertEqual([(r.article, r.stock) for r in got], [(a, s) for a, s, _ in expected])
        for r, (_, _, days) in zip(got, expected):
            self.assertAlmostEqual(r.days_left, days, places=6)

    def test_zero_orders_not_in_risk(self):
        conn = sqlite3.connect(":memory:")
        conn.executescript(db.SCHEMA)
        conn.execute("INSERT INTO stocks VALUES ('2026-11-30', 'NEW-ART', 'Коледино', 5)")
        rows = report.stock_forecast(conn)
        self.assertIsNone(rows[0].days_left)
        self.assertEqual(report.risk_zone(rows), [])


if __name__ == "__main__":
    unittest.main()
