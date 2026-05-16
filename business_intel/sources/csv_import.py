from __future__ import annotations

import csv
import io
import sqlite3
from pathlib import Path

from business_intel.db import upsert_company
from business_intel.quality import score_company, score_marketing_readiness


def import_csv(conn: sqlite3.Connection, path: Path | str, default_source: str = "csv_import") -> int:
    with Path(path).open(newline="", encoding="utf-8-sig") as handle:
        return import_csv_handle(conn, handle, default_source)


def import_csv_text(conn: sqlite3.Connection, csv_text: str, default_source: str = "browser_upload") -> int:
    return import_csv_handle(conn, io.StringIO(csv_text), default_source)


def import_csv_handle(conn: sqlite3.Connection, handle, default_source: str) -> int:
    count = 0
    reader = csv.DictReader(handle)
    if not reader.fieldnames:
        raise ValueError("CSV file must include a header row")
    normalized_headers = {header.strip() for header in reader.fieldnames if header}
    name_headers = {"name", "Company Name", "Business Name"}
    if not normalized_headers.intersection(name_headers):
        raise ValueError("CSV file must include a 'name', 'Company Name', or 'Business Name' column")

    for raw_row in reader:
        row = {key.strip(): (value.strip() if isinstance(value, str) else value) for key, value in raw_row.items() if key}
        if not any(row.values()):
            continue
        source = row.get("source") or default_source
        company_id = upsert_company(conn, row, source)
        score, grade = score_company(conn, company_id)
        marketing_score, marketing_grade = score_marketing_readiness(conn, company_id)
        conn.execute(
            """
            UPDATE companies
            SET quality_score = ?, quality_grade = ?,
                marketing_score = ?, marketing_grade = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (score, grade, marketing_score, marketing_grade, company_id),
        )
        count += 1
    conn.commit()
    return count
