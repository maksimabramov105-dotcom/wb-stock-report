"""Точка входа: загрузка данных → отчёт → Google Sheets/CSV → Telegram.

    python main.py                 # всё сразу
    python main.py --no-telegram   # без отправки в Telegram
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

from wb_report import db, outputs, report

ROOT = Path(__file__).resolve().parent


def load_env(path: Path) -> None:
    """Минимальный разбор .env без внешних зависимостей. Переменные окружения важнее файла."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Недельный отчёт WB и контроль остатков")
    parser.add_argument("--data", type=Path, default=ROOT / "data", help="папка с orders/sales/stocks.json")
    parser.add_argument("--db", type=Path, default=None, help="путь к SQLite (по умолчанию из DB_PATH)")
    parser.add_argument("--no-telegram", action="store_true", help="не отправлять сообщение в Telegram")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    load_env(ROOT / ".env")
    log = logging.getLogger("main")

    db_path = args.db or Path(os.getenv("DB_PATH", ROOT / "wb.sqlite3"))
    conn = db.connect(db_path)
    stats = db.load_all(conn, args.data)
    log.info("Загружено: %s", stats.inserted)

    rows = report.weekly_report(conn)
    for row in rows:
        log.info("%s", row)

    sheet_id = os.getenv("GOOGLE_SHEET_ID")
    creds = os.getenv("GOOGLE_CREDENTIALS_FILE")
    if sheet_id and creds:
        url = outputs.to_google_sheet(creds, sheet_id, report.REPORT_HEADER, rows)
        log.info("Google Таблица обновлена: %s", url)
    else:
        log.info("GOOGLE_SHEET_ID / GOOGLE_CREDENTIALS_FILE не заданы — выгружаю только CSV")
    csv_path = ROOT / "output" / "report.csv"
    outputs.to_csv(csv_path, report.REPORT_HEADER, rows)
    log.info("CSV: %s", csv_path)

    forecast = report.stock_forecast(conn)
    message = report.risk_message(forecast)
    print(message)

    token, chat_id = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if args.no_telegram:
        log.info("Отправка в Telegram отключена флагом --no-telegram")
    elif token and chat_id:
        outputs.send_telegram(token, chat_id, message)
        log.info("Сообщение отправлено в Telegram")
    else:
        log.warning("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID не заданы — сообщение не отправлено")
    return 0


if __name__ == "__main__":
    sys.exit(main())
