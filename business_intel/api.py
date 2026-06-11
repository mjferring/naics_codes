from __future__ import annotations

import csv
import io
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
    upsert_company,
    upsert_executive_person,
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

    paint_unlikely = first(params, "paint_unlikely")
    if paint_unlikely == "1":
        where.append("paint_unlikely = 1")
    elif paint_unlikely != "all":
        where.append("paint_unlikely = 0")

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
    "paint_unlikely",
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


def create_company(conn: sqlite3.Connection, data: dict) -> dict:
    name = str(data.get("name") or "").strip()
    if not name:
        return {"error": "invalid_value", "message": "Company name is required."}
    row = {
        "name": name,
        "website": data.get("website"),
        "naics_code": data.get("naics_code"),
        "naics_title": data.get("naics_title"),
        "phone": data.get("phone"),
        "email": data.get("email"),
        "street": data.get("street"),
        "city": data.get("city"),
        "state": data.get("state"),
        "postal_code": data.get("postal_code"),
    }
    company_id = upsert_company(conn, row, "manual_add")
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
    return {"ok": True, "company_id": company_id, "quality_score": q_score, "quality_grade": q_grade}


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
        elif field == "paint_unlikely":
            value = 1 if str(value).lower() in ("1", "true", "yes") else 0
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


def export_csv(conn: sqlite3.Connection, query_string: str) -> tuple[bytes, str]:
    """Return a CSV bytes object of filtered companies plus their primary decision maker."""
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

    where_sql = "WHERE " + " AND ".join(where) if where else ""
    rows = conn.execute(
        f"""
        SELECT * FROM company_search
        {where_sql}
        ORDER BY marketing_score DESC, quality_score DESC
        LIMIT 10000
        """,
        values,
    ).fetchall()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "Company", "Website", "Phone", "Email", "LinkedIn",
        "Street", "City", "State", "ZIP", "NAICS", "NAICS Title",
        "Employees", "Revenue", "Quality Score", "Marketing Score",
        "Decision Maker", "DM Title", "DM Email", "DM Phone", "DM LinkedIn",
    ])
    for company in rows:
        exec_row = conn.execute(
            """
            SELECT * FROM executives
            WHERE company_id = ?
            ORDER BY
                CASE WHEN email IS NOT NULL THEN 0 ELSE 1 END,
                contact_confidence DESC,
                slot ASC
            LIMIT 1
            """,
            (company["id"],),
        ).fetchone()
        ex = dict(exec_row) if exec_row else {}
        dm_name = " ".join(p for p in (ex.get("first_name"), ex.get("last_name")) if p).strip()
        writer.writerow([
            company["name"],
            company["website"] or "",
            company["phone"] or "",
            company["email"] or "",
            company["linkedin_url"] or "",
            company["street"] or "",
            company["city"] or "",
            company["state"] or "",
            company["postal_code"] or "",
            company["primary_naics"] or "",
            company["naics_title"] or "",
            company["employee_count"] if company["employee_count"] is not None else "",
            company["annual_revenue"] if company["annual_revenue"] is not None else "",
            company["quality_score"],
            company["marketing_score"],
            dm_name,
            ex.get("title") or "",
            ex.get("email") or "",
            ex.get("direct_phone") or "",
            ex.get("linkedin_url") or "",
        ])

    filename = f"leads_{state or 'all'}.csv"
    return output.getvalue().encode("utf-8"), filename


def update_candidate(conn: sqlite3.Connection, candidate_id: int, action: str) -> dict:
    """Approve or reject an AI field candidate.  Approving promotes the value."""
    if action not in ("approve", "reject"):
        return {"error": "invalid_action", "message": "action must be 'approve' or 'reject'"}
    candidate = conn.execute(
        "SELECT * FROM ai_field_candidates WHERE id = ?", (candidate_id,)
    ).fetchone()
    if not candidate:
        return {"error": "not_found"}

    new_status = "approved" if action == "approve" else "rejected"
    conn.execute("UPDATE ai_field_candidates SET status = ? WHERE id = ?", (new_status, candidate_id))

    if action == "approve":
        ctype = candidate["candidate_type"]
        company_id = candidate["company_id"]
        confidence = max(float(candidate["confidence"] or 0), 0.85)
        source_url = candidate["source_url"]

        if ctype == "company_field":
            field = candidate["field_name"]
            value = candidate["field_value"]
            if field in COMPANY_EDITABLE_FIELDS and value:
                if field == "website":
                    value = clean_url(value) or value
                promote_company_field(conn, company_id, field, value, confidence, "manual_candidate_review", source_url)

        elif ctype == "executive":
            try:
                data = json.loads(candidate["field_value"])
                first_name = data.get("first_name") or ""
                last_name = data.get("last_name") or ""
                if first_name and last_name:
                    upsert_executive_person(
                        conn, company_id, first_name, last_name,
                        data.get("title"), data.get("email"), data.get("direct_phone"),
                        data.get("linkedin_url"), confidence, "manual_candidate_review", source_url,
                    )
            except (json.JSONDecodeError, KeyError, ValueError):
                pass

        elif ctype == "location":
            try:
                data = json.loads(candidate["field_value"])
                if data.get("city") and data.get("state"):
                    conn.execute(
                        """
                        INSERT INTO locations (
                            company_id, street, city, state, postal_code, country, confidence, source
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            company_id,
                            empty_to_none(data.get("street")),
                            data["city"],
                            data["state"],
                            empty_to_none(data.get("postal_code")),
                            empty_to_none(data.get("country")) or "US",
                            confidence,
                            "manual_candidate_review",
                        ),
                    )
            except (json.JSONDecodeError, KeyError):
                pass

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
    return {"ok": True, "status": new_status}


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
