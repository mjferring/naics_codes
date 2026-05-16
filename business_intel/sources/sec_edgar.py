from __future__ import annotations

import json
import re
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
from difflib import SequenceMatcher

# SEC requires a descriptive User-Agent identifying the tool.
EDGAR_AGENT = "BusinessIntelBuilder/0.1 (local-sales-research-tool)"
TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{}.json"

# Forms to capture and how to classify them.
RELEVANT_FORMS = {
    "8-K", "10-K", "10-Q", "20-F", "S-1", "S-1/A",
    "DEF 14A", "SC 13D", "SC 13D/A", "SC 13G", "SC 13G/A",
}

FORM_INTEL_TYPE = {
    "8-K":      "buying_signal",
    "S-1":      "buying_signal",
    "S-1/A":    "buying_signal",
    "SC 13D":   "buying_signal",
    "SC 13D/A": "buying_signal",
    "SC 13G":   "buying_signal",
    "SC 13G/A": "buying_signal",
    "10-K":     "news",
    "10-Q":     "news",
    "20-F":     "news",
    "DEF 14A":  "news",
}

FORM_LABEL = {
    "8-K":      "8-K Current Report",
    "10-K":     "10-K Annual Report",
    "10-Q":     "10-Q Quarterly Report",
    "20-F":     "20-F Annual Report (Foreign Private Issuer)",
    "S-1":      "S-1 IPO Registration",
    "S-1/A":    "S-1/A Amended IPO Registration",
    "DEF 14A":  "DEF 14A Proxy Statement",
    "SC 13D":   "Schedule 13D — Major Ownership Disclosure",
    "SC 13D/A": "Schedule 13D/A — Amended Ownership Disclosure",
    "SC 13G":   "Schedule 13G — Passive Ownership Disclosure",
    "SC 13G/A": "Schedule 13G/A — Amended Passive Ownership Disclosure",
}

FORM_RELEVANCE = {
    "S-1":      95,
    "S-1/A":    90,
    "8-K":      85,
    "SC 13D":   80,
    "SC 13D/A": 78,
    "SC 13G":   75,
    "SC 13G/A": 73,
    "10-K":     75,
    "20-F":     72,
    "10-Q":     68,
    "DEF 14A":  65,
}

FORM_SALES_USE = {
    "buying_signal": (
        "Material SEC disclosure — review for funding rounds, acquisitions, leadership changes, "
        "strategic shifts, or significant ownership changes that create outreach opportunities."
    ),
    "news": (
        "Required financial disclosure — use revenue trends, risk factors, strategic priorities, "
        "and segment data to personalize outreach and understand the company's current focus."
    ),
}


def _fetch(url: str) -> str:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": EDGAR_AGENT, "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return resp.read(10_000_000).decode("utf-8", errors="replace")


def load_company_tickers() -> dict:
    """Fetch SEC company_tickers.json — maps index → {cik_str, ticker, title}."""
    return json.loads(_fetch(TICKERS_URL))


def _normalize(name: str) -> str:
    """Strip legal suffixes and punctuation for loose comparison."""
    name = name.lower().strip()
    name = re.sub(
        r"\b(inc\.?|incorporated|llc\.?|corp\.?|corporation|co\.?|company|"
        r"ltd\.?|limited|lp\.?|l\.p\.?|plc\.?|the|group|holdings?|enterprises?|"
        r"international|industries|services|solutions)\b",
        "",
        name,
    )
    name = re.sub(r"[^a-z0-9\s]", " ", name)
    return re.sub(r"\s+", " ", name).strip()


def find_cik(company_name: str, tickers: dict) -> str | None:
    """
    Return the best-matching CIK from the SEC ticker list.
    Returns None if no match scores >= 0.82 after name normalisation.
    Uses exact match first, then SequenceMatcher on candidates sharing
    the same first three characters for speed.
    """
    needle = _normalize(company_name)
    if not needle:
        return None

    # Build normalised-name → CIK index on first call (cheap — ~10k entries).
    name_index: dict[str, str] = {}
    for entry in tickers.values():
        norm = _normalize(entry.get("title", ""))
        if norm and norm not in name_index:
            name_index[norm] = str(entry["cik_str"])

    # Exact match.
    if needle in name_index:
        return name_index[needle]

    # Fuzzy match restricted to names sharing first 3 chars.
    prefix = needle[:3]
    candidates = [(norm, cik) for norm, cik in name_index.items() if norm.startswith(prefix)]

    best_score = 0.0
    best_cik = None
    for norm, cik in candidates:
        score = SequenceMatcher(None, needle, norm).ratio()
        if score > best_score:
            best_score = score
            best_cik = cik

    return best_cik if best_score >= 0.82 else None


def get_submissions(cik: str) -> dict | None:
    """Fetch the EDGAR submissions JSON for a given CIK."""
    try:
        return json.loads(_fetch(SUBMISSIONS_URL.format(cik.zfill(10))))
    except (urllib.error.URLError, json.JSONDecodeError, TimeoutError, OSError):
        return None


def _filing_url(cik: str, accession: str, primary_doc: str) -> str:
    if accession and primary_doc:
        acc = accession.replace("-", "")
        return f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc}/{primary_doc}"
    return (
        f"https://www.sec.gov/cgi-bin/browse-edgar"
        f"?action=getcompany&CIK={cik}&type=&dateb=&owner=include&count=40"
    )


def extract_filings(submissions: dict, limit: int = 30) -> list[dict]:
    """Pull the most recent relevant filings from a submissions payload."""
    recent = submissions.get("filings", {}).get("recent", {})
    forms = recent.get("form", [])
    dates = recent.get("filingDate", [])
    accessions = recent.get("accessionNumber", [])
    primary_docs = recent.get("primaryDocument", [])
    descriptions = recent.get("primaryDocDescription", [])
    cik = str(submissions.get("cik", ""))

    filings: list[dict] = []
    for i, form in enumerate(forms):
        if form not in RELEVANT_FORMS:
            continue
        acc = accessions[i] if i < len(accessions) else ""
        doc = primary_docs[i] if i < len(primary_docs) else ""
        desc = (descriptions[i] if i < len(descriptions) else "").strip()
        date = dates[i] if i < len(dates) else ""
        filings.append({
            "form": form,
            "date": date,
            "url": _filing_url(cik, acc, doc),
            "description": desc,
            "cik": cik,
        })
        if len(filings) >= limit:
            break

    return filings


def enrich_from_edgar(
    conn: sqlite3.Connection,
    company_ids: list[int],
    tickers: dict | None = None,
) -> tuple[int, int]:
    """
    For each company, search SEC EDGAR for public filings and store them
    as company_intel entries. Returns (companies_checked, intel_items_added).

    Pass a pre-loaded tickers dict to avoid re-fetching it for every batch.
    """
    if tickers is None:
        try:
            tickers = load_company_tickers()
        except (urllib.error.URLError, json.JSONDecodeError, TimeoutError, OSError):
            return 0, 0

    seen = 0
    added = 0

    for company_id in company_ids:
        company = conn.execute(
            "SELECT name FROM companies WHERE id = ?", (company_id,)
        ).fetchone()
        if not company or not company["name"]:
            continue

        seen += 1
        try:
            cik = find_cik(company["name"], tickers)
            if not cik:
                continue
            submissions = get_submissions(cik)
            if not submissions:
                continue
            filings = extract_filings(submissions)
        except Exception:
            continue

        for filing in filings:
            form = filing["form"]
            intel_type = FORM_INTEL_TYPE.get(form, "news")
            label = FORM_LABEL.get(form, form)
            date_str = filing["date"]
            title = f"{label} ({date_str})" if date_str else label
            summary = filing["description"] or f"SEC {form} public disclosure filed {date_str}."
            relevance = FORM_RELEVANCE.get(form, 65)
            sales_use = FORM_SALES_USE.get(intel_type, "Review for sales context.")

            cursor = conn.execute(
                """
                INSERT OR IGNORE INTO company_intel (
                    company_id, intel_type, title, summary, url, source, source_url,
                    relevance_score, confidence, sales_use, published_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    company_id,
                    intel_type,
                    title[:300],
                    summary[:1000],
                    filing["url"],
                    "sec_edgar",
                    filing["url"],
                    relevance,
                    0.95,
                    sales_use,
                    date_str or None,
                ),
            )
            added += cursor.rowcount

        # Record the confirmed CIK as an observation for future lookups.
        conn.execute(
            """
            INSERT INTO observations (company_id, field_name, field_value, confidence, source)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT DO NOTHING
            """,
            (company_id, "sec_cik", cik, 0.95, "sec_edgar"),
        )

    conn.commit()
    return seen, added
