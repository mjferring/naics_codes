from __future__ import annotations

import sqlite3
from datetime import datetime


def grade(score: float) -> str:
    if score >= 85:
        return "A"
    if score >= 70:
        return "B"
    if score >= 55:
        return "C"
    if score >= 40:
        return "D"
    return "F"


def score_company(conn: sqlite3.Connection, company_id: int) -> tuple[float, str]:
    company = conn.execute("SELECT * FROM companies WHERE id = ?", (company_id,)).fetchone()
    if not company:
        raise ValueError(f"Unknown company id {company_id}")

    locations = conn.execute("SELECT * FROM locations WHERE company_id = ?", (company_id,)).fetchall()
    naics = conn.execute("SELECT * FROM company_naics WHERE company_id = ?", (company_id,)).fetchall()
    observations = conn.execute("SELECT * FROM observations WHERE company_id = ?", (company_id,)).fetchall()
    verifications = {
        row["field_name"]: row
        for row in conn.execute(
            """
            SELECT * FROM field_verifications
            WHERE company_id = ?
            ORDER BY checked_at DESC
            """,
            (company_id,),
        ).fetchall()
    }

    earned = 0.0
    possible = 0.0

    def add_component(field_name: str, weight: float, present: bool, optional: bool = False) -> None:
        nonlocal earned, possible
        verification = verifications.get(field_name)
        if optional and verification and verification["status"] == "verified_absent":
            return
        possible += weight
        if present:
            earned += weight
        elif verification and verification["status"] == "verified":
            earned += weight * 0.8

    add_component("name", 10, bool(company["name"]))
    add_component("website", 14, bool(company["website"]))
    add_component("naics", 12, bool(company["primary_naics"] or naics))
    add_component("phone", 8, bool(company["phone"]), optional=True)
    add_component("email", 8, bool(company["email"]), optional=True)
    add_component("city_state", 10, any(loc["city"] and loc["state"] for loc in locations))
    add_component("street_postal_code", 6, any(loc["street"] and loc["postal_code"] for loc in locations))
    add_component("employee_count", 8, company["employee_count"] is not None, optional=True)
    add_component("annual_revenue", 8, company["annual_revenue"] is not None, optional=True)
    add_component("linkedin_url", 5, bool(company["linkedin_url"]), optional=True)

    score = (earned / possible * 89.0) if possible else 0.0

    sources = {row["source"] for row in observations} | {row["source"] for row in naics} | {row["source"] for row in locations}
    sources |= {row["source"] for row in verifications.values()}
    score += min(len(sources) * 3, 9)

    recent_bonus = 0
    for row in observations[:50]:
        observed_at = row["observed_at"]
        try:
            age_days = (datetime.utcnow() - datetime.fromisoformat(observed_at.replace("Z", ""))).days
        except ValueError:
            age_days = 0
        if age_days <= 365:
            recent_bonus = 2
            break
    if any(row["status"] == "verified" for row in verifications.values()):
        recent_bonus = max(recent_bonus, 2)
    score += recent_bonus

    score = max(0.0, min(100.0, round(score, 1)))
    return score, grade(score)


def score_marketing_readiness(conn: sqlite3.Connection, company_id: int) -> tuple[float, str]:
    company = conn.execute("SELECT * FROM companies WHERE id = ?", (company_id,)).fetchone()
    if not company:
        raise ValueError(f"Unknown company id {company_id}")

    locations = conn.execute("SELECT * FROM locations WHERE company_id = ?", (company_id,)).fetchall()
    naics = conn.execute("SELECT * FROM company_naics WHERE company_id = ?", (company_id,)).fetchall()
    profile = conn.execute("SELECT * FROM company_profiles WHERE company_id = ?", (company_id,)).fetchone()
    executives = conn.execute("SELECT * FROM executives WHERE company_id = ?", (company_id,)).fetchall()
    expenses = conn.execute("SELECT * FROM business_expenses WHERE company_id = ?", (company_id,)).fetchall()
    intelligence = conn.execute("SELECT * FROM company_intel WHERE company_id = ?", (company_id,)).fetchall()
    verifications = conn.execute("SELECT * FROM field_verifications WHERE company_id = ?", (company_id,)).fetchall()
    official_sources = conn.execute("SELECT * FROM official_field_sources WHERE company_id = ?", (company_id,)).fetchall()

    score = 0.0

    # Targeting and segmentation: can we define the audience, vertical, and buying context?
    score += 6 if company["primary_naics"] or naics else 0
    score += 4 if profile and profile["primary_sic_code"] else 0
    score += 4 if any(loc["city"] and loc["state"] for loc in locations) else 0
    score += 4 if company["employee_count"] is not None or (profile and profile["location_employee_size_range"]) else 0
    score += 4 if company["annual_revenue"] is not None or (profile and profile["location_sales_volume_range"]) else 0
    score += 3 if profile and profile["type_of_business"] else 0

    # Reachability: can campaigns reach the account and named people?
    score += 6 if company["website"] else 0
    score += 5 if company["phone"] else 0
    score += 6 if company["email"] else 0
    score += 4 if company["linkedin_url"] else 0
    score += min(sum(1 for ex in executives if ex["first_name"] and ex["last_name"]) * 2, 8)
    score += min(sum(1 for ex in executives if ex["email"]) * 4, 8)
    score += min(sum(1 for ex in executives if ex["direct_phone"]) * 4, 8)

    # Personalization: can messaging be specific instead of generic?
    score += 8 if profile and profile["description"] else 0
    score += min(len(intelligence) * 3, 12)
    score += min(len(expenses) * 1.5, 9)
    score += 4 if profile and profile["year_established"] else 0
    score += 3 if profile and profile["credit_score_alpha"] else 0

    # Modern campaign readiness: usable digital and verified source surface.
    verified = [row for row in verifications if row["status"] == "verified"]
    verified_absent = [row for row in verifications if row["status"] == "verified_absent"]
    score += min(len(verified) * 2.5, 10)
    score += min(len(official_sources) * 0.5, 8)
    score += 3 if verified_absent else 0

    score = max(0.0, min(100.0, round(score, 1)))
    return score, grade(score)


def rescore_all(conn: sqlite3.Connection) -> int:
    ids = [row["id"] for row in conn.execute("SELECT id FROM companies").fetchall()]
    for company_id in ids:
        score, score_grade = score_company(conn, company_id)
        marketing_score, marketing_grade = score_marketing_readiness(conn, company_id)
        conn.execute(
            """
            UPDATE companies
            SET quality_score = ?, quality_grade = ?,
                marketing_score = ?, marketing_grade = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (score, score_grade, marketing_score, marketing_grade, company_id),
        )
    conn.commit()
    return len(ids)
