from __future__ import annotations

import json
import sqlite3
from urllib.parse import parse_qs, urlparse

from business_intel.db import (
    clean_url,
    empty_to_none,
    promote_company_field,
    promote_executive_field,
    record_official_source,
    rows_to_dicts,
    to_float,
    to_int,
)
from business_intel.quality import score_company, score_marketing_readiness


def list_companies(conn: sqlite3.Connection, query_string: str) -> dict:
    params = parse_qs(urlparse("?" + query_string).query)
    where = []
    values = []

    search = first(params, "q")
    if search:
        where.append("(name LIKE ? OR website LIKE ? OR city LIKE ?)")
        like = f"%{search}%"
        values.extend([like, like, like])

    naics = first(params, "naics")
    if naics:
        where.append("primary_naics LIKE ?")
        values.append(f"{naics}%")

    state = first(params, "state")
    if state:
        where.append("state = ?")
        values.append(state.upper())

    min_score = parse_float(first(params, "min_score"), "min_score")
    if min_score is not None:
        where.append("quality_score >= ?")
        values.append(min_score)

    min_marketing = parse_float(first(params, "min_marketing"), "min_marketing")
    if min_marketing is not None:
        where.append("marketing_score >= ?")
        values.append(min_marketing)

    order_by = first(params, "sort") or "quality_score"
    allowed_sort = {
        "name": "name COLLATE NOCASE",
        "quality_score": "quality_score",
        "marketing_score": "marketing_score",
        "state": "state",
        "naics": "primary_naics",
        "updated": "updated_at",
        "employees": "employee_count",
        "revenue": "annual_revenue",
    }
    order_sql = allowed_sort.get(order_by, "quality_score")
    direction = "ASC" if first(params, "dir") == "asc" else "DESC"

    limit = min(max(parse_int(first(params, "limit"), "limit", default=100), 1), 5000)
    offset = max(parse_int(first(params, "offset"), "offset", default=0), 0)
    where_sql = "WHERE " + " AND ".join(where) if where else ""

    rows = conn.execute(
        f"""
        SELECT * FROM company_search
        {where_sql}
        ORDER BY {order_sql} {direction}
        LIMIT ? OFFSET ?
        """,
        (*values, limit, offset),
    ).fetchall()
    total = conn.execute(f"SELECT COUNT(*) AS count FROM company_search {where_sql}", values).fetchone()["count"]

    return {"companies": rows_to_dicts(rows), "total": total, "limit": limit, "offset": offset}


def company_detail(conn: sqlite3.Connection, company_id: int) -> dict:
    company = conn.execute("SELECT * FROM company_search WHERE id = ?", (company_id,)).fetchone()
    if not company:
        return {"error": "not_found"}
    naics = conn.execute("SELECT * FROM company_naics WHERE company_id = ? ORDER BY confidence DESC", (company_id,)).fetchall()
    locations = conn.execute("SELECT * FROM locations WHERE company_id = ? ORDER BY confidence DESC", (company_id,)).fetchall()
    observations = conn.execute(
        "SELECT * FROM observations WHERE company_id = ? ORDER BY observed_at DESC LIMIT 200",
        (company_id,),
    ).fetchall()
    profile = conn.execute("SELECT * FROM company_profiles WHERE company_id = ?", (company_id,)).fetchone()
    executives = conn.execute(
        "SELECT * FROM executives WHERE company_id = ? ORDER BY slot, observed_at DESC",
        (company_id,),
    ).fetchall()
    sic = conn.execute(
        "SELECT * FROM company_sic WHERE company_id = ? ORDER BY slot, confidence DESC",
        (company_id,),
    ).fetchall()
    expenses = conn.execute(
        "SELECT * FROM business_expenses WHERE company_id = ? ORDER BY expense_type",
        (company_id,),
    ).fetchall()
    verifications = conn.execute(
        """
        SELECT * FROM field_verifications
        WHERE company_id = ?
        ORDER BY checked_at DESC, field_name
        """,
        (company_id,),
    ).fetchall()
    official_sources = conn.execute(
        """
        SELECT * FROM official_field_sources
        WHERE company_id = ?
        ORDER BY table_name, field_name
        """,
        (company_id,),
    ).fetchall()
    intelligence = conn.execute(
        """
        SELECT * FROM company_intel
        WHERE company_id = ?
        ORDER BY relevance_score DESC, COALESCE(published_at, discovered_at) DESC
        LIMIT 200
        """,
        (company_id,),
    ).fetchall()
    spider_runs = conn.execute(
        """
        SELECT * FROM spider_runs
        WHERE company_id = ?
        ORDER BY started_at DESC
        LIMIT 10
        """,
        (company_id,),
    ).fetchall()
    ai_runs = conn.execute(
        """
        SELECT * FROM ai_extraction_runs
        WHERE company_id = ?
        ORDER BY started_at DESC
        LIMIT 10
        """,
        (company_id,),
    ).fetchall()
    ai_candidates = conn.execute(
        """
        SELECT * FROM ai_field_candidates
        WHERE company_id = ?
        ORDER BY created_at DESC, confidence DESC
        LIMIT 200
        """,
        (company_id,),
    ).fetchall()
    return {
        "company": dict(company),
        "naics": rows_to_dicts(naics),
        "locations": rows_to_dicts(locations),
        "profile": dict(profile) if profile else None,
        "executives": rows_to_dicts(executives),
        "sic": rows_to_dicts(sic),
        "expenses": rows_to_dicts(expenses),
        "verifications": rows_to_dicts(verifications),
        "official_sources": rows_to_dicts(official_sources),
        "observations": rows_to_dicts(observations),
        "intelligence": rows_to_dicts(intelligence),
        "spider_runs": rows_to_dicts(spider_runs),
        "ai_runs": rows_to_dicts(ai_runs),
        "ai_candidates": rows_to_dicts(ai_candidates),
    }


def stats(conn: sqlite3.Connection) -> dict:
    row = conn.execute(
        """
        SELECT
          COUNT(*) AS companies,
          AVG(quality_score) AS avg_score,
          AVG(marketing_score) AS avg_marketing_score,
          SUM(CASE WHEN website IS NOT NULL THEN 1 ELSE 0 END) AS with_websites,
          SUM(CASE WHEN email IS NOT NULL THEN 1 ELSE 0 END) AS with_emails,
          SUM(CASE WHEN phone IS NOT NULL THEN 1 ELSE 0 END) AS with_phones,
          (SELECT COUNT(*) FROM company_intel) AS intel_items
        FROM companies
        """
    ).fetchone()
    grades = conn.execute(
        "SELECT quality_grade, COUNT(*) AS count FROM companies GROUP BY quality_grade ORDER BY quality_grade"
    ).fetchall()
    states = conn.execute(
        "SELECT state, COUNT(*) AS count FROM company_search WHERE state IS NOT NULL GROUP BY state ORDER BY count DESC LIMIT 20"
    ).fetchall()
    return {
        "summary": dict(row),
        "grades": rows_to_dicts(grades),
        "states": rows_to_dicts(states),
    }


COMPANY_EDITABLE_FIELDS = {
    "name", "website", "phone", "email", "linkedin_url",
    "employee_count", "annual_revenue", "primary_naics", "naics_title",
}
PROFILE_EDITABLE_FIELDS = {
    "description", "parent_company_name", "fax", "type_of_business",
    "location_type", "year_established", "square_footage", "credit_score_alpha",
    "federal_contractor", "record_type",
}
LOCATION_EDITABLE_FIELDS = {"street", "city", "state", "postal_code"}
EXECUTIVE_EDITABLE_FIELDS = {
    "first_name", "last_name", "title", "email", "direct_phone", "linkedin_url",
}


def update_company_field(conn: sqlite3.Connection, company_id: int, table: str, field: str, raw_value) -> dict:
    if not conn.execute("SELECT id FROM companies WHERE id = ?", (company_id,)).fetchone():
        return {"error": "not_found"}

    value = empty_to_none(raw_value) if raw_value is not None else None

    if table == "company":
        if field not in COMPANY_EDITABLE_FIELDS:
            return {"error": "invalid_field", "message": f"'{field}' is not an editable company field."}
        if field == "name" and not value:
            return {"error": "invalid_value", "message": "Company name cannot be empty."}
        if field == "employee_count":
            value = to_int(value)
        elif field == "annual_revenue":
            value = to_float(value)
        elif field == "website":
            value = clean_url(value) if value else None
        if value is None:
            conn.execute(
                f"UPDATE companies SET {field} = NULL, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (company_id,),
            )
        else:
            promote_company_field(conn, company_id, field, value, 1.0, "manual_edit", None)

    elif table == "profile":
        if field not in PROFILE_EDITABLE_FIELDS:
            return {"error": "invalid_field", "message": f"'{field}' is not an editable profile field."}
        if field == "year_established":
            value = to_int(value)
        if conn.execute("SELECT company_id FROM company_profiles WHERE company_id = ?", (company_id,)).fetchone():
            conn.execute(
                f"UPDATE company_profiles SET {field} = ?, updated_at = CURRENT_TIMESTAMP WHERE company_id = ?",
                (value, company_id),
            )
        else:
            conn.execute(
                f"INSERT INTO company_profiles (company_id, {field}) VALUES (?, ?)",
                (company_id, value),
            )
        if value is not None:
            record_official_source(conn, company_id, "company_profiles", field, value, 1.0, "manual_edit", None)

    elif table == "location":
        if field not in LOCATION_EDITABLE_FIELDS:
            return {"error": "invalid_field", "message": f"'{field}' is not an editable location field."}
        best = conn.execute(
            "SELECT id FROM locations WHERE company_id = ? ORDER BY confidence DESC LIMIT 1",
            (company_id,),
        ).fetchone()
        if best:
            conn.execute(f"UPDATE locations SET {field} = ? WHERE id = ?", (value, best["id"]))
        else:
            conn.execute(
                "INSERT INTO locations (company_id, street, city, state, postal_code, confidence, source) VALUES (?, ?, ?, ?, ?, 1.0, 'manual_edit')",
                (
                    company_id,
                    value if field == "street" else None,
                    value if field == "city" else None,
                    value if field == "state" else None,
                    value if field == "postal_code" else None,
                ),
            )

    else:
        return {"error": "invalid_table", "message": f"Unknown table '{table}'."}

    q_score, q_grade = score_company(conn, company_id)
    m_score, m_grade = score_marketing_readiness(conn, company_id)
    conn.execute(
        """
        UPDATE companies
        SET quality_score = ?, quality_grade = ?, marketing_score = ?, marketing_grade = ?,
            updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """,
        (q_score, q_grade, m_score, m_grade, company_id),
    )
    conn.commit()
    return {"ok": True, "quality_score": q_score, "quality_grade": q_grade}


def update_executive_field(conn: sqlite3.Connection, executive_id: int, field: str, raw_value) -> dict:
    if field not in EXECUTIVE_EDITABLE_FIELDS:
        return {"error": "invalid_field", "message": f"'{field}' is not an editable executive field."}
    executive = conn.execute("SELECT * FROM executives WHERE id = ?", (executive_id,)).fetchone()
    if not executive:
        return {"error": "not_found"}
    value = empty_to_none(raw_value) if raw_value is not None else None
    if field in ("email", "direct_phone", "linkedin_url"):
        if value is None:
            conn.execute(
                f"UPDATE executives SET {field} = NULL, observed_at = CURRENT_TIMESTAMP WHERE id = ?",
                (executive_id,),
            )
        else:
            promote_executive_field(conn, executive_id, field, value, 1.0, "manual_edit", None)
    else:
        conn.execute(
            f"UPDATE executives SET {field} = ?, observed_at = CURRENT_TIMESTAMP WHERE id = ?",
            (value, executive_id),
        )
        if value is not None:
            record_official_source(
                conn, executive["company_id"], f"executives:{executive_id}", field, value, 1.0, "manual_edit", None
            )
    conn.commit()
    return {"ok": True}


def dumps(payload: dict) -> bytes:
    return json.dumps(payload, default=str).encode("utf-8")


def first(params: dict[str, list[str]], key: str) -> str | None:
    values = params.get(key)
    if not values:
        return None
    value = values[0].strip()
    return value or None


def parse_int(value: str | None, field: str, default: int) -> int:
    if value is None:
        return default
    try:
        return int(value)
    except ValueError as exc:
        raise ValueError(f"{field} must be an integer") from exc


def parse_float(value: str | None, field: str) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except ValueError as exc:
        raise ValueError(f"{field} must be a number") from exc
