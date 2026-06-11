"""Duplicate company detection and merging."""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from typing import Any


# Tables where we can just UPDATE company_id (no unique constraints involving it)
_SIMPLE_REPARENT = [
    "locations",
    "observations",
    "spider_runs",
    "ai_extraction_runs",
    "ai_field_candidates",
]

# Tables with UNIQUE constraints involving company_id — use INSERT OR IGNORE then DELETE
_UNIQUE_REPARENT = [
    "company_naics",
    "company_sic",
    "business_expenses",
    "field_verifications",
    "official_field_sources",
    "company_intel",
    "executives",
]

# company_profiles has company_id as PRIMARY KEY (handled separately)

# Fields to carry over from duplicate to keeper if keeper's value is NULL
_FILL_FIELDS = [
    "website", "phone", "email", "employee_count", "annual_revenue",
    "linkedin_url", "primary_naics", "naics_title",
]


def _norm_phone(phone: str | None) -> str:
    if not phone:
        return ""
    return re.sub(r"\D", "", str(phone))


def _norm_street(street: str | None) -> str:
    if not street:
        return ""
    return re.sub(r"\s+", " ", str(street).lower().strip())


def _table_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()]


def find_exact_duplicates(conn: sqlite3.Connection) -> list[dict]:
    """
    Find groups of companies where normalized_name + phone + street all match.
    Requires at least one of phone/street to be non-empty (to avoid matching
    blank-blank-blank records spuriously).
    """
    rows = conn.execute(
        """
        SELECT c.id, c.name, c.normalized_name, c.phone, c.email, c.website,
               c.quality_score, c.marketing_score, c.updated_at,
               l.street, l.city, l.state, l.postal_code
        FROM companies c
        LEFT JOIN locations l ON l.id = (
            SELECT id FROM locations WHERE company_id = c.id
            ORDER BY confidence DESC LIMIT 1
        )
        ORDER BY c.normalized_name, c.id
        """
    ).fetchall()

    groups: dict[tuple, list[dict]] = defaultdict(list)
    for row in rows:
        key = (row["normalized_name"], _norm_phone(row["phone"]), _norm_street(row["street"]))
        groups[key].append(dict(row))

    result = []
    for (norm_name, norm_phone, norm_street), companies in groups.items():
        if len(companies) < 2:
            continue
        # Skip groups where phone AND street are both empty — too ambiguous
        if not norm_phone and not norm_street:
            continue
        # Sort: best quality first, then earliest id
        companies.sort(key=lambda c: (-c["quality_score"], c["id"]))
        result.append({
            "key": {"normalized_name": norm_name, "phone": norm_phone, "street": norm_street},
            "companies": companies,
        })

    return result


def find_likely_duplicates(conn: sqlite3.Connection) -> list[dict]:
    """
    Find groups with matching normalized_name that are NOT exact matches.
    These need human review.
    """
    exact_groups = find_exact_duplicates(conn)
    exact_ids: set[int] = {c["id"] for g in exact_groups for c in g["companies"]}

    # Use a placeholder list; if no exact_ids, exclude nothing (use -1 as a no-op)
    exclude = list(exact_ids) if exact_ids else [-1]
    placeholders = ",".join("?" * len(exclude))
    rows = conn.execute(
        f"""
        SELECT c.id, c.name, c.normalized_name, c.phone, c.email, c.website,
               c.quality_score, c.marketing_score, c.updated_at,
               l.street, l.city, l.state, l.postal_code
        FROM companies c
        LEFT JOIN locations l ON l.id = (
            SELECT id FROM locations WHERE company_id = c.id
            ORDER BY confidence DESC LIMIT 1
        )
        WHERE c.id NOT IN ({placeholders})
        ORDER BY c.normalized_name, c.id
        """,
        exclude,
    ).fetchall()

    groups: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        groups[row["normalized_name"]].append(dict(row))

    result = []
    for norm_name, companies in groups.items():
        if len(companies) < 2:
            continue
        companies.sort(key=lambda c: (-c["quality_score"], c["id"]))
        result.append({"normalized_name": norm_name, "companies": companies})

    return result


def merge_companies(conn: sqlite3.Connection, keep_id: int, delete_ids: list[int]) -> dict:
    """
    Merge delete_ids into keep_id. Transfers all child records and fills
    empty fields on the keeper from duplicates. Returns a summary dict.
    """
    c = conn.cursor()

    keeper = c.execute("SELECT * FROM companies WHERE id = ?", (keep_id,)).fetchone()
    if not keeper:
        return {"error": "keep_company_not_found"}

    merged = 0
    for del_id in delete_ids:
        dup = c.execute("SELECT * FROM companies WHERE id = ?", (del_id,)).fetchone()
        if not dup:
            continue

        # Fill empty fields on keeper from duplicate
        updates: dict[str, Any] = {}
        for field in _FILL_FIELDS:
            try:
                if keeper[field] is None and dup[field] is not None:
                    updates[field] = dup[field]
            except IndexError:
                pass
        if updates:
            set_sql = ", ".join(f"{k} = ?" for k in updates)
            c.execute(
                f"UPDATE companies SET {set_sql}, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (*updates.values(), keep_id),
            )
            keeper = c.execute("SELECT * FROM companies WHERE id = ?", (keep_id,)).fetchone()

        # Re-parent tables with no unique conflict
        for table in _SIMPLE_REPARENT:
            c.execute(f"UPDATE {table} SET company_id = ? WHERE company_id = ?", (keep_id, del_id))

        # Re-parent tables with UNIQUE constraints: INSERT OR IGNORE then DELETE
        for table in _UNIQUE_REPARENT:
            cols = _table_columns(conn, table)
            cols_sql = ", ".join(cols)
            select_parts = [f"? /* company_id */" if col == "company_id" else col for col in cols]
            select_sql = ", ".join(select_parts)
            c.execute(
                f"INSERT OR IGNORE INTO {table} ({cols_sql}) "
                f"SELECT {select_sql} FROM {table} WHERE company_id = ?",
                (keep_id, del_id),
            )
            c.execute(f"DELETE FROM {table} WHERE company_id = ?", (del_id,))

        # company_profiles: single row keyed by company_id
        has_profile = c.execute(
            "SELECT 1 FROM company_profiles WHERE company_id = ?", (keep_id,)
        ).fetchone()
        dup_profile = c.execute(
            "SELECT 1 FROM company_profiles WHERE company_id = ?", (del_id,)
        ).fetchone()
        if dup_profile:
            if not has_profile:
                profile_cols = _table_columns(conn, "company_profiles")
                cols_sql = ", ".join(profile_cols)
                select_parts = [f"? /* company_id */" if col == "company_id" else col for col in profile_cols]
                select_sql = ", ".join(select_parts)
                c.execute(
                    f"INSERT OR IGNORE INTO company_profiles ({cols_sql}) "
                    f"SELECT {select_sql} FROM company_profiles WHERE company_id = ?",
                    (keep_id, del_id),
                )
            c.execute("DELETE FROM company_profiles WHERE company_id = ?", (del_id,))

        # Delete the duplicate
        c.execute("DELETE FROM companies WHERE id = ?", (del_id,))
        merged += 1

    conn.commit()
    return {"kept_id": keep_id, "merged": merged}


def delete_company(conn: sqlite3.Connection, company_id: int) -> dict:
    """Hard-delete a company and all its related data (CASCADE)."""
    row = conn.execute("SELECT id FROM companies WHERE id = ?", (company_id,)).fetchone()
    if not row:
        return {"error": "not_found"}
    conn.execute("DELETE FROM companies WHERE id = ?", (company_id,))
    conn.commit()
    return {"deleted": company_id}
