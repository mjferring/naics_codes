from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Iterable

DB_PATH = Path("data/business_intel.sqlite3")

# Shared blocklist used by website discovery and AI extraction to filter
# non-company-owned hosts (directories, data brokers, social media, etc.).
BAD_HOST_FRAGMENTS: frozenset[str] = frozenset({
    "facebook.com", "linkedin.com", "instagram.com", "twitter.com", "x.com",
    "youtube.com", "yelp.com", "bbb.org", "chamberofcommerce.com", "mapquest.com",
    "dnb.com", "zoominfo.com", "apollo.io", "buzzfile.com", "opencorporates.com",
    "fastline.com", "localsearch.com",
})


def connect(db_path: Path | str = DB_PATH) -> sqlite3.Connection:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 30000")  # wait up to 30s for locks
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS companies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            normalized_name TEXT NOT NULL,
            website TEXT,
            primary_naics TEXT,
            naics_title TEXT,
            phone TEXT,
            email TEXT,
            employee_count INTEGER,
            annual_revenue REAL,
            linkedin_url TEXT,
            quality_score REAL NOT NULL DEFAULT 0,
            quality_grade TEXT NOT NULL DEFAULT 'Unscored',
            marketing_score REAL NOT NULL DEFAULT 0,
            marketing_grade TEXT NOT NULL DEFAULT 'Unscored',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(normalized_name, website)
        );

        CREATE TABLE IF NOT EXISTS company_naics (
            company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
            naics_code TEXT NOT NULL,
            title TEXT,
            confidence REAL NOT NULL DEFAULT 0.7,
            source TEXT NOT NULL,
            observed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(company_id, naics_code, source)
        );

        CREATE TABLE IF NOT EXISTS locations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
            street TEXT,
            city TEXT,
            state TEXT,
            postal_code TEXT,
            country TEXT NOT NULL DEFAULT 'US',
            confidence REAL NOT NULL DEFAULT 0.7,
            source TEXT NOT NULL,
            observed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS observations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
            field_name TEXT NOT NULL,
            field_value TEXT NOT NULL,
            confidence REAL NOT NULL DEFAULT 0.7,
            source TEXT NOT NULL,
            source_url TEXT,
            observed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS enrichment_jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            connector TEXT NOT NULL,
            status TEXT NOT NULL,
            filters_json TEXT,
            started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            finished_at TEXT,
            records_seen INTEGER NOT NULL DEFAULT 0,
            records_changed INTEGER NOT NULL DEFAULT 0,
            message TEXT
        );

        CREATE TABLE IF NOT EXISTS spider_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            company_id INTEGER REFERENCES companies(id) ON DELETE CASCADE,
            status TEXT NOT NULL,
            started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            finished_at TEXT,
            pages_seen INTEGER NOT NULL DEFAULT 0,
            findings_added INTEGER NOT NULL DEFAULT 0,
            message TEXT
        );

        CREATE TABLE IF NOT EXISTS company_intel (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
            intel_type TEXT NOT NULL,
            title TEXT NOT NULL,
            summary TEXT,
            url TEXT,
            source TEXT NOT NULL,
            source_url TEXT,
            relevance_score REAL NOT NULL DEFAULT 0,
            confidence REAL NOT NULL DEFAULT 0.6,
            sales_use TEXT,
            discovered_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            published_at TEXT,
            UNIQUE(company_id, url, intel_type)
        );

        CREATE TABLE IF NOT EXISTS company_profiles (
            company_id INTEGER PRIMARY KEY REFERENCES companies(id) ON DELETE CASCADE,
            parent_company_name TEXT,
            description TEXT,
            fax TEXT,
            primary_sic_code TEXT,
            primary_sic_description TEXT,
            primary_sic_year_appeared INTEGER,
            location_employee_size_range TEXT,
            location_sales_volume_range TEXT,
            corporate_employee_count INTEGER,
            corporate_sales_volume REAL,
            type_of_business TEXT,
            location_type TEXT,
            iusa_number TEXT,
            parent_iusa_number TEXT,
            subsidiary_iusa_number TEXT,
            ein TEXT,
            fortune_1000_ranking INTEGER,
            source_last_updated TEXT,
            years_in_database INTEGER,
            year_established INTEGER,
            square_footage TEXT,
            home_business TEXT,
            credit_score_alpha TEXT,
            government_office TEXT,
            own_or_lease TEXT,
            firm_or_individual TEXT,
            affiliated_records INTEGER,
            affiliated_locations INTEGER,
            federal_contractor TEXT,
            census_block_group TEXT,
            record_type TEXT,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS executives (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
            slot INTEGER NOT NULL DEFAULT 0,
            first_name TEXT,
            last_name TEXT,
            title TEXT,
            gender TEXT,
            source TEXT NOT NULL,
            observed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(company_id, slot, source)
        );

        CREATE TABLE IF NOT EXISTS company_sic (
            company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
            sic_code TEXT NOT NULL,
            title TEXT,
            slot INTEGER NOT NULL DEFAULT 0,
            confidence REAL NOT NULL DEFAULT 0.75,
            source TEXT NOT NULL,
            observed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(company_id, sic_code, source)
        );

        CREATE TABLE IF NOT EXISTS business_expenses (
            company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
            expense_type TEXT NOT NULL,
            expense_range TEXT NOT NULL,
            source TEXT NOT NULL,
            observed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(company_id, expense_type, source)
        );

        CREATE TABLE IF NOT EXISTS field_verifications (
            company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
            field_name TEXT NOT NULL,
            status TEXT NOT NULL,
            field_value TEXT,
            confidence REAL NOT NULL DEFAULT 0.6,
            source TEXT NOT NULL,
            source_url TEXT,
            checked_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            note TEXT,
            PRIMARY KEY(company_id, field_name, source)
        );

        CREATE TABLE IF NOT EXISTS official_field_sources (
            company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
            table_name TEXT NOT NULL,
            field_name TEXT NOT NULL,
            field_value TEXT,
            confidence REAL NOT NULL DEFAULT 0.7,
            source TEXT NOT NULL,
            source_url TEXT,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(company_id, table_name, field_name)
        );

        CREATE TABLE IF NOT EXISTS ai_extraction_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            company_id INTEGER REFERENCES companies(id) ON DELETE CASCADE,
            model TEXT NOT NULL,
            status TEXT NOT NULL,
            started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            finished_at TEXT,
            pages_seen INTEGER NOT NULL DEFAULT 0,
            candidates_added INTEGER NOT NULL DEFAULT 0,
            input_tokens INTEGER,
            output_tokens INTEGER,
            message TEXT
        );

        CREATE TABLE IF NOT EXISTS ai_field_candidates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id INTEGER NOT NULL REFERENCES ai_extraction_runs(id) ON DELETE CASCADE,
            company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
            candidate_type TEXT NOT NULL,
            field_name TEXT NOT NULL,
            field_value TEXT,
            confidence REAL NOT NULL DEFAULT 0,
            source_url TEXT,
            evidence TEXT,
            recommendation TEXT NOT NULL DEFAULT 'review',
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        """
    )
    ensure_columns(
        conn,
        "companies",
        {
            "marketing_score": "REAL NOT NULL DEFAULT 0",
            "marketing_grade": "TEXT NOT NULL DEFAULT 'Unscored'",
            "paint_unlikely": "INTEGER NOT NULL DEFAULT 0",
        },
    )
    ensure_columns(
        conn,
        "locations",
        {
            "zip_four": "TEXT",
            "carrier_route": "TEXT",
            "delivery_point_barcode": "TEXT",
            "county": "TEXT",
        },
    )
    ensure_columns(
        conn,
        "executives",
        {
            "email": "TEXT",
            "direct_phone": "TEXT",
            "linkedin_url": "TEXT",
            "contact_confidence": "REAL NOT NULL DEFAULT 0",
        },
    )
    conn.executescript(
        """
        DROP VIEW IF EXISTS company_search;

        CREATE VIEW company_search AS
        SELECT
            c.id,
            c.name,
            c.website,
            c.primary_naics,
            c.naics_title,
            c.phone,
            c.email,
            c.employee_count,
            c.annual_revenue,
            c.linkedin_url,
            c.quality_score,
            c.quality_grade,
            c.marketing_score,
            c.marketing_grade,
            c.paint_unlikely,
            c.updated_at,
            l.street,
            l.city,
            l.state,
            l.postal_code,
            l.country
        FROM companies c
        LEFT JOIN locations l ON l.id = (
            SELECT id FROM locations
            WHERE company_id = c.id
            ORDER BY confidence DESC, observed_at DESC
            LIMIT 1
        );
        """
    )
    conn.commit()


def normalize_name(name: str) -> str:
    keep = []
    for char in name.lower().strip():
        keep.append(char if char.isalnum() else " ")
    return " ".join("".join(keep).split())


def ensure_columns(conn: sqlite3.Connection, table: str, columns: dict[str, str]) -> None:
    existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    for name, declaration in columns.items():
        if name not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")


def upsert_company(conn: sqlite3.Connection, row: dict[str, Any], source: str) -> int:
    row = normalize_upload_row(row)
    name = (row.get("name") or "").strip()
    if not name:
        raise ValueError("Company name is required")

    website = clean_url(row.get("website"))
    normalized_name = normalize_name(name)
    if website:
        existing = conn.execute(
            """
            SELECT id FROM companies
            WHERE normalized_name = ?
              AND (website = ? OR website IS NULL)
            ORDER BY website IS NOT NULL DESC
            LIMIT 1
            """,
            (normalized_name, website),
        ).fetchone()
    else:
        existing = conn.execute(
            """
            SELECT id FROM companies
            WHERE normalized_name = ?
              AND website IS NULL
            LIMIT 1
            """,
            (normalized_name,),
        ).fetchone()

    fields = {
        "name": name,
        "website": website,
        "primary_naics": first_naics(row.get("naics_code")),
        "naics_title": empty_to_none(row.get("naics_title")),
        "phone": empty_to_none(row.get("phone")),
        "email": empty_to_none(row.get("email")),
        "employee_count": to_int(row.get("employee_count")),
        "annual_revenue": to_float(row.get("annual_revenue")),
        "linkedin_url": empty_to_none(row.get("linkedin_url")),
    }

    if existing:
        company_id = int(existing["id"])
        for key, value in fields.items():
            if value is not None:
                promote_company_field(conn, company_id, key, value, 0.75, source, None)
    else:
        cursor = conn.execute(
            """
            INSERT INTO companies (
                name, normalized_name, website, primary_naics, naics_title, phone, email,
                employee_count, annual_revenue, linkedin_url
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                fields["name"],
                normalized_name,
                fields["website"],
                fields["primary_naics"],
                fields["naics_title"],
                fields["phone"],
                fields["email"],
                fields["employee_count"],
                fields["annual_revenue"],
                fields["linkedin_url"],
            ),
        )
        company_id = int(cursor.lastrowid)
        for key, value in fields.items():
            if value is not None:
                record_official_source(conn, company_id, "companies", key, value, 0.75, source, None)

    for code, title, slot in extract_naics(row):
        conn.execute(
            """
            INSERT OR IGNORE INTO company_naics (company_id, naics_code, title, confidence, source)
            VALUES (?, ?, ?, ?, ?)
            """,
            (company_id, code, title, 0.85 if slot == 0 else 0.78, source),
        )

    if any(row.get(k) for k in ("street", "city", "state", "postal_code", "county")):
        conn.execute(
            """
            INSERT INTO locations (
                company_id, street, city, state, postal_code, zip_four, carrier_route,
                delivery_point_barcode, county, country, confidence, source
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                company_id,
                empty_to_none(row.get("street")),
                empty_to_none(row.get("city")),
                empty_to_none(row.get("state")),
                empty_to_none(row.get("postal_code")),
                empty_to_none(row.get("zip_four")),
                empty_to_none(row.get("carrier_route")),
                empty_to_none(row.get("delivery_point_barcode")),
                empty_to_none(row.get("county")),
                empty_to_none(row.get("country")) or "US",
                0.8,
                source,
            ),
        )

    upsert_company_profile(conn, company_id, row, source)
    upsert_executives(conn, company_id, row, source)
    upsert_sic_codes(conn, company_id, row, source)
    upsert_expenses(conn, company_id, row, source)

    for key, value in row.items():
        if value not in (None, ""):
            conn.execute(
                """
                INSERT INTO observations (company_id, field_name, field_value, confidence, source)
                VALUES (?, ?, ?, ?, ?)
                """,
                (company_id, key, str(value), 0.75, source),
            )

    return company_id


COMPANY_OFFICIAL_FIELDS = {
    "name",
    "website",
    "primary_naics",
    "naics_title",
    "phone",
    "email",
    "employee_count",
    "annual_revenue",
    "linkedin_url",
    "paint_unlikely",
}


def promote_company_field(
    conn: sqlite3.Connection,
    company_id: int,
    field_name: str,
    value: Any,
    confidence: float,
    source: str,
    source_url: str | None,
) -> bool:
    if field_name not in COMPANY_OFFICIAL_FIELDS:
        raise ValueError(f"Unsupported official company field: {field_name}")
    clean_value = empty_to_none(value)
    if clean_value is None:
        return False
    current = conn.execute(f"SELECT {field_name} FROM companies WHERE id = ?", (company_id,)).fetchone()
    current_value = current[field_name] if current else None
    current_source = conn.execute(
        """
        SELECT confidence FROM official_field_sources
        WHERE company_id = ? AND table_name = 'companies' AND field_name = ?
        """,
        (company_id, field_name),
    ).fetchone()
    current_confidence = float(current_source["confidence"]) if current_source else 0.0
    should_update = current_value in (None, "") or confidence >= current_confidence + 0.05
    if should_update:
        conn.execute(
            f"UPDATE companies SET {field_name} = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (clean_value, company_id),
        )
        record_official_source(conn, company_id, "companies", field_name, clean_value, confidence, source, source_url)
        return True
    if str(current_value) == str(clean_value) and confidence > current_confidence:
        record_official_source(conn, company_id, "companies", field_name, clean_value, confidence, source, source_url)
    return False


def record_official_source(
    conn: sqlite3.Connection,
    company_id: int,
    table_name: str,
    field_name: str,
    field_value: Any,
    confidence: float,
    source: str,
    source_url: str | None,
) -> None:
    conn.execute(
        """
        INSERT INTO official_field_sources (
            company_id, table_name, field_name, field_value, confidence, source, source_url
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(company_id, table_name, field_name) DO UPDATE SET
            field_value = excluded.field_value,
            confidence = excluded.confidence,
            source = excluded.source,
            source_url = excluded.source_url,
            updated_at = CURRENT_TIMESTAMP
        """,
        (company_id, table_name, field_name, str(field_value), confidence, source, source_url),
    )


def clean_url(value: Any) -> str | None:
    text = empty_to_none(value)
    if not text:
        return None
    if text.startswith(("http://", "https://")):
        return text.rstrip("/")
    return f"https://{text.rstrip('/')}"


def empty_to_none(value: Any) -> Any | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def normalize_upload_row(row: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(row)
    aliases = {
        "Company Name": "name",
        "Business Name": "name",
        "Parent Company Name": "parent_company_name",
        "Executive First Name": "executive_first_name",
        "Executive Last Name": "executive_last_name",
        "Executive Title": "executive_title",
        "Executive Gender": "executive_gender",
        "Executive Email": "executive_email",
        "Executive Direct Phone": "executive_direct_phone",
        "Executive Phone": "executive_direct_phone",
        "Executive LinkedIn": "executive_linkedin_url",
        "Address": "street",
        "City": "city",
        "State": "state",
        "ZIP Code": "postal_code",
        "ZIP Four": "zip_four",
        "Carrier Route": "carrier_route",
        "Delivery Point Barcode": "delivery_point_barcode",
        "County": "county",
        "Phone Number Combined": "phone",
        "Fax Number Combined": "fax",
        "Website": "website",
        "Company Description": "description",
        "Primary SIC Code": "primary_sic_code",
        "Primary SIC Description": "primary_sic_description",
        "Primary SIC Year Appeared": "primary_sic_year_appeared",
        "Primary NAICS": "naics_code",
        "Primary NAICS Description": "naics_title",
        "Location Employee Size Range": "location_employee_size_range",
        "Location Employee Size Actual": "employee_count",
        "Location Sales Volume Range": "location_sales_volume_range",
        "Location Sales Volume Actual": "annual_revenue",
        "Corporate Employee Size Actual": "corporate_employee_count",
        "Corporate Sales Volume Actual": "corporate_sales_volume",
        "Type of Business": "type_of_business",
        "Location Type": "location_type",
        "IUSA Number": "iusa_number",
        "Parent IUSA Number": "parent_iusa_number",
        "Subsidiary IUSA Number": "subsidiary_iusa_number",
        "EIN 1": "ein",
        "Fortune 1000 Ranking": "fortune_1000_ranking",
        "Last Updated On": "source_last_updated",
        "Years In Database": "years_in_database",
        "Year Established": "year_established",
        "Square Footage": "square_footage",
        "Home Business": "home_business",
        "Credit Score Alpha": "credit_score_alpha",
        "Government Office": "government_office",
        "Own or Lease": "own_or_lease",
        "Firm or Individual": "firm_or_individual",
        "Affiliated Records": "affiliated_records",
        "Affiliated Locations": "affiliated_locations",
        "Federal Contractor": "federal_contractor",
        "Census Block Group": "census_block_group",
        "Record Type": "record_type",
    }
    for source_key, target_key in aliases.items():
        if target_key not in normalized and empty_to_none(row.get(source_key)) is not None:
            normalized[target_key] = row[source_key]
    return normalized


def extract_naics(row: dict[str, Any]) -> list[tuple[str, str | None, int]]:
    codes: list[tuple[str, str | None, int]] = []
    for code in split_naics(row.get("naics_code")):
        codes.append((code, empty_to_none(row.get("naics_title")), 0))
    for slot in range(1, 7):
        code = first_naics(row.get(f"NAICS {slot}"))
        if code:
            codes.append((code, empty_to_none(row.get(f"NAICS {slot} Description")), slot))
    seen = set()
    unique = []
    for code, title, slot in codes:
        if code not in seen:
            unique.append((code, title, slot))
            seen.add(code)
    return unique


def split_naics(value: Any) -> list[str]:
    text = empty_to_none(value)
    if not text:
        return []
    codes = []
    for part in text.replace(";", ",").split(","):
        code = "".join(ch for ch in part if ch.isdigit())
        if code:
            codes.append(code)
    return codes


def first_naics(value: Any) -> str | None:
    codes = split_naics(value)
    return codes[0] if codes else None


def upsert_company_profile(conn: sqlite3.Connection, company_id: int, row: dict[str, Any], source: str) -> None:
    values = {
        "parent_company_name": empty_to_none(row.get("parent_company_name")),
        "description": empty_to_none(row.get("description")),
        "fax": empty_to_none(row.get("fax")),
        "primary_sic_code": empty_to_none(row.get("primary_sic_code")),
        "primary_sic_description": empty_to_none(row.get("primary_sic_description")),
        "primary_sic_year_appeared": to_int(row.get("primary_sic_year_appeared")),
        "location_employee_size_range": empty_to_none(row.get("location_employee_size_range")),
        "location_sales_volume_range": empty_to_none(row.get("location_sales_volume_range")),
        "corporate_employee_count": to_int(row.get("corporate_employee_count")),
        "corporate_sales_volume": to_float(row.get("corporate_sales_volume")),
        "type_of_business": empty_to_none(row.get("type_of_business")),
        "location_type": empty_to_none(row.get("location_type")),
        "iusa_number": empty_to_none(row.get("iusa_number")),
        "parent_iusa_number": empty_to_none(row.get("parent_iusa_number")),
        "subsidiary_iusa_number": empty_to_none(row.get("subsidiary_iusa_number")),
        "ein": empty_to_none(row.get("ein")),
        "fortune_1000_ranking": to_int(row.get("fortune_1000_ranking")),
        "source_last_updated": empty_to_none(row.get("source_last_updated")),
        "years_in_database": to_int(row.get("years_in_database")),
        "year_established": to_int(row.get("year_established")),
        "square_footage": empty_to_none(row.get("square_footage")),
        "home_business": empty_to_none(row.get("home_business")),
        "credit_score_alpha": empty_to_none(row.get("credit_score_alpha")),
        "government_office": empty_to_none(row.get("government_office")),
        "own_or_lease": empty_to_none(row.get("own_or_lease")),
        "firm_or_individual": empty_to_none(row.get("firm_or_individual")),
        "affiliated_records": to_int(row.get("affiliated_records")),
        "affiliated_locations": to_int(row.get("affiliated_locations")),
        "federal_contractor": empty_to_none(row.get("federal_contractor")),
        "census_block_group": empty_to_none(row.get("census_block_group")),
        "record_type": empty_to_none(row.get("record_type")),
    }
    if not any(value is not None for value in values.values()):
        return
    columns = ", ".join(["company_id", *values.keys()])
    placeholders = ", ".join(["?", *["?"] * len(values)])
    updates = ", ".join(f"{key} = COALESCE(excluded.{key}, {key})" for key in values)
    conn.execute(
        f"""
        INSERT INTO company_profiles ({columns})
        VALUES ({placeholders})
        ON CONFLICT(company_id) DO UPDATE SET {updates}, updated_at = CURRENT_TIMESTAMP
        """,
        (company_id, *values.values()),
    )
    for key, value in values.items():
        if value is not None:
            record_official_source(conn, company_id, "company_profiles", key, value, 0.75, source, None)


def upsert_executives(conn: sqlite3.Connection, company_id: int, row: dict[str, Any], source: str) -> None:
    slots = [(
        0,
        "executive_first_name",
        "executive_last_name",
        "executive_title",
        "executive_gender",
        "executive_email",
        "executive_direct_phone",
        "executive_linkedin_url",
    )]
    for slot in range(1, 8):
        slots.append((
            slot,
            f"Executive First Name {slot}",
            f"Executive Last Name {slot}",
            f"Executive Title {slot}",
            f"Executive Gender {slot}",
            f"Executive Email {slot}",
            f"Executive Direct Phone {slot}",
            f"Executive LinkedIn {slot}",
        ))
    seen_people = set()
    for slot, first_key, last_key, title_key, gender_key, email_key, phone_key, linkedin_key in slots:
        first = empty_to_none(row.get(first_key))
        last = empty_to_none(row.get(last_key))
        title = empty_to_none(row.get(title_key))
        gender = empty_to_none(row.get(gender_key))
        email = empty_to_none(row.get(email_key))
        phone = empty_to_none(row.get(phone_key))
        linkedin = empty_to_none(row.get(linkedin_key))
        if not any((first, last, title, gender, email, phone, linkedin)):
            continue
        person_key = (first or "", last or "", title or "")
        if person_key in seen_people:
            continue
        seen_people.add(person_key)
        conn.execute(
            """
            INSERT INTO executives (
                company_id, slot, first_name, last_name, title, gender, email,
                direct_phone, linkedin_url, contact_confidence, source
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(company_id, slot, source) DO UPDATE SET
                first_name = COALESCE(excluded.first_name, first_name),
                last_name = COALESCE(excluded.last_name, last_name),
                title = COALESCE(excluded.title, title),
                gender = COALESCE(excluded.gender, gender),
                email = COALESCE(excluded.email, email),
                direct_phone = COALESCE(excluded.direct_phone, direct_phone),
                linkedin_url = COALESCE(excluded.linkedin_url, linkedin_url),
                contact_confidence = MAX(contact_confidence, excluded.contact_confidence)
            """,
            (company_id, slot, first, last, title, gender, email, phone, linkedin, 0.75 if any((email, phone, linkedin)) else 0, source),
        )
        executive = conn.execute(
            "SELECT id FROM executives WHERE company_id = ? AND slot = ? AND source = ?",
            (company_id, slot, source),
        ).fetchone()
        if executive:
            executive_id = int(executive["id"])
            for field_name, value in (("email", email), ("direct_phone", phone), ("linkedin_url", linkedin)):
                if value:
                    record_official_source(conn, company_id, f"executives:{executive_id}", field_name, value, 0.75, source, None)


def promote_executive_field(
    conn: sqlite3.Connection,
    executive_id: int,
    field_name: str,
    value: Any,
    confidence: float,
    source: str,
    source_url: str | None,
) -> bool:
    if field_name not in {"email", "direct_phone", "linkedin_url"}:
        raise ValueError(f"Unsupported executive contact field: {field_name}")
    clean_value = empty_to_none(value)
    if clean_value is None:
        return False
    executive = conn.execute("SELECT * FROM executives WHERE id = ?", (executive_id,)).fetchone()
    if not executive:
        return False
    current_value = executive[field_name]
    current_source = conn.execute(
        """
        SELECT confidence FROM official_field_sources
        WHERE company_id = ? AND table_name = ? AND field_name = ?
        """,
        (executive["company_id"], f"executives:{executive_id}", field_name),
    ).fetchone()
    current_confidence = float(current_source["confidence"]) if current_source else float(executive["contact_confidence"] or 0)
    should_update = current_value in (None, "") or confidence >= current_confidence + 0.05
    if should_update:
        conn.execute(
            f"""
            UPDATE executives
            SET {field_name} = ?, contact_confidence = MAX(contact_confidence, ?), observed_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (clean_value, confidence, executive_id),
        )
        record_official_source(conn, executive["company_id"], f"executives:{executive_id}", field_name, clean_value, confidence, source, source_url)
        return True
    if str(current_value) == str(clean_value) and confidence > current_confidence:
        record_official_source(conn, executive["company_id"], f"executives:{executive_id}", field_name, clean_value, confidence, source, source_url)
    return False


def upsert_executive_person(
    conn: sqlite3.Connection,
    company_id: int,
    first_name: str,
    last_name: str,
    title: str | None,
    email: str | None,
    direct_phone: str | None,
    linkedin_url: str | None,
    confidence: float,
    source: str,
    source_url: str | None,
) -> int:
    first = empty_to_none(first_name)
    last = empty_to_none(last_name)
    if not first or not last:
        raise ValueError("Executive person requires first and last name")
    existing = conn.execute(
        """
        SELECT * FROM executives
        WHERE company_id = ?
          AND lower(first_name) = lower(?)
          AND lower(last_name) = lower(?)
        ORDER BY contact_confidence DESC, id
        LIMIT 1
        """,
        (company_id, first, last),
    ).fetchone()
    if existing:
        executive_id = int(existing["id"])
        new_title = empty_to_none(title)
        if new_title and (not existing["title"] or source == "company_spider_people"):
            conn.execute(
                "UPDATE executives SET title = ?, observed_at = CURRENT_TIMESTAMP WHERE id = ?",
                (new_title, executive_id),
            )
        conn.execute(
            """
            UPDATE executives
            SET source = COALESCE(source, ?),
                observed_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (source, executive_id),
        )
    else:
        max_slot = conn.execute(
            "SELECT COALESCE(MAX(slot), 0) AS slot FROM executives WHERE company_id = ?",
            (company_id,),
        ).fetchone()["slot"]
        cursor = conn.execute(
            """
            INSERT INTO executives (
                company_id, slot, first_name, last_name, title, email, direct_phone,
                linkedin_url, contact_confidence, source
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                company_id,
                int(max_slot) + 1,
                first,
                last,
                empty_to_none(title),
                empty_to_none(email),
                empty_to_none(direct_phone),
                empty_to_none(linkedin_url),
                confidence if any((email, direct_phone, linkedin_url)) else 0,
                source,
            ),
        )
        executive_id = int(cursor.lastrowid)

    for field_name, value in (("email", email), ("direct_phone", direct_phone), ("linkedin_url", linkedin_url)):
        if value:
            promote_executive_field(conn, executive_id, field_name, value, confidence, source, source_url)
    if title:
        record_official_source(conn, company_id, f"executives:{executive_id}", "title", title, confidence, source, source_url)
    return executive_id


def upsert_sic_codes(conn: sqlite3.Connection, company_id: int, row: dict[str, Any], source: str) -> None:
    sic_codes = []
    primary = empty_to_none(row.get("primary_sic_code"))
    if primary:
        sic_codes.append((primary, empty_to_none(row.get("primary_sic_description")), 0))
    for slot in range(1, 7):
        code = empty_to_none(row.get(f"SIC Code {slot}"))
        if code:
            sic_codes.append((code, empty_to_none(row.get(f"SIC Code {slot} Description")), slot))
    for code, title, slot in sic_codes:
        conn.execute(
            """
            INSERT OR IGNORE INTO company_sic (company_id, sic_code, title, slot, confidence, source)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (company_id, code, title, slot, 0.82 if slot == 0 else 0.75, source),
        )


def upsert_expenses(conn: sqlite3.Connection, company_id: int, row: dict[str, Any], source: str) -> None:
    for key, value in row.items():
        if "expense" not in key.lower() and "expenses" not in key.lower():
            continue
        amount = empty_to_none(value)
        if not amount:
            continue
        expense_type = key.replace("  ", " ").replace(" Expenses", "").replace(" Expense", "").strip()
        conn.execute(
            """
            INSERT OR IGNORE INTO business_expenses (company_id, expense_type, expense_range, source)
            VALUES (?, ?, ?, ?)
            """,
            (company_id, expense_type, amount, source),
        )


def to_int(value: Any) -> int | None:
    text = empty_to_none(value)
    if not text:
        return None
    try:
        return int(float(str(text).replace(",", "").replace("$", "")))
    except ValueError:
        return None


def to_float(value: Any) -> float | None:
    text = empty_to_none(value)
    if not text:
        return None
    try:
        return float(str(text).replace(",", "").replace("$", ""))
    except ValueError:
        return None


def rows_to_dicts(rows: Iterable[sqlite3.Row]) -> list[dict[str, Any]]:
    return [dict(row) for row in rows]
