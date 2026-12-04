"""Выгрузка отчёта (Google Sheets или CSV) и отправка в Telegram."""

from __future__ import annotations

import csv
import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

log = logging.getLogger(__name__)


def to_csv(path: Path, header: list[str], rows: list[list]) -> None:
    """Перезаписывает файл целиком: повторный запуск не дублирует строки."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f, delimiter=";")
        writer.writerow(header)
        writer.writerows(rows)


def to_google_sheet(
    credentials_file: str, spreadsheet_id: str, header: list[str], rows: list[list], sheet_title: str = "Отчёт"
) -> str:
    """Очищает лист и записывает отчёт заново. Возвращает ссылку на таблицу."""
    import gspread  # импорт здесь, чтобы CSV-режим работал без библиотеки

    client = gspread.service_account(filename=credentials_file)
    book = client.open_by_key(spreadsheet_id)
    try:
        sheet = book.worksheet(sheet_title)
    except gspread.WorksheetNotFound:
        sheet = book.add_worksheet(title=sheet_title, rows=100, cols=len(header))
    values = [header] + [["" if v is None else v for v in row] for row in rows]
    sheet.clear()
    sheet.update(values, "A1", value_input_option="RAW")
    sheet.format("A1:G1", {"textFormat": {"bold": True}})
    sheet.format(f"A{len(values)}:G{len(values)}", {"textFormat": {"bold": True}})
    return book.url


def send_telegram(token: str, chat_id: str, text: str, timeout: float = 10) -> None:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    data = urllib.parse.urlencode({"chat_id": chat_id, "text": text}).encode()
    try:
        with urllib.request.urlopen(url, data=data, timeout=timeout) as resp:
            body = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        # Токен в тексте ошибки не выводим.
        raise RuntimeError(f"Telegram API вернул HTTP {e.code}: {e.read().decode(errors='ignore')}") from None
    if not body.get("ok"):
        raise RuntimeError(f"Telegram API: {body}")
