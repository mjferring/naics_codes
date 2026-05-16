from __future__ import annotations

import re
import sqlite3
import urllib.error
import urllib.request
from html import unescape


EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
PHONE_RE = re.compile(r"(?:(?:\+1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4})")


def enrich_from_websites(conn: sqlite3.Connection, company_ids: list[int]) -> tuple[int, int]:
    seen = 0
    changed = 0
    for company_id in company_ids:
        company = conn.execute("SELECT id, website, email, phone FROM companies WHERE id = ?", (company_id,)).fetchone()
        if not company or not company["website"]:
            continue
        seen += 1
        try:
            html = fetch(company["website"])
        except (urllib.error.URLError, TimeoutError, ValueError):
            continue

        text = strip_html(html)
        emails = sorted(set(EMAIL_RE.findall(text)))
        phones = sorted(set(PHONE_RE.findall(text)))
        updates = {}
        if emails and not company["email"]:
            updates["email"] = emails[0]
        if phones and not company["phone"]:
            updates["phone"] = phones[0]

        for field, value in updates.items():
            conn.execute(
                f"UPDATE companies SET {field} = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (value, company_id),
            )
            conn.execute(
                """
                INSERT INTO observations (company_id, field_name, field_value, confidence, source, source_url)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (company_id, field, value, 0.55, "website_scrape", company["website"]),
            )
            changed += 1

    conn.commit()
    return seen, changed


def fetch(url: str) -> str:
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "BusinessIntelBuilder/0.1 (+local research tool)"},
    )
    with urllib.request.urlopen(request, timeout=8) as response:
        content_type = response.headers.get("content-type", "")
        if "text/html" not in content_type and "text/plain" not in content_type:
            raise ValueError(f"Unsupported content type: {content_type}")
        return response.read(500_000).decode("utf-8", errors="replace")


def strip_html(html: str) -> str:
    html = re.sub(r"(?is)<script.*?</script>|<style.*?</style>", " ", html)
    html = re.sub(r"(?s)<[^>]+>", " ", html)
    return unescape(re.sub(r"\s+", " ", html))

