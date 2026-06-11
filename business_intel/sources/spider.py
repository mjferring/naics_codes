from __future__ import annotations

import re
import ssl
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from html import unescape

from typing import Any, Callable

from business_intel.db import promote_company_field, promote_executive_field, upsert_company, upsert_executive_person
from business_intel.quality import score_company, score_marketing_readiness


MAX_BYTES = 700_000
CRAWL_DELAY = 1.5  # seconds between page fetches — polite overnight crawling
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
PHONE_RE = re.compile(r"(?:(?:\+1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4})")
KEYWORD_WEIGHTS = {
    "funding": 18,
    "raised": 16,
    "expansion": 15,
    "new location": 15,
    "hiring": 14,
    "careers": 12,
    "partnership": 14,
    "launch": 13,
    "award": 10,
    "acquisition": 18,
    "contract": 13,
    "customer": 8,
    "case study": 10,
    "press": 7,
    "news": 7,
    "blog": 5,
}
SOCIAL_HOSTS = {
    "linkedin.com": "LinkedIn profile or post",
    "facebook.com": "Facebook page or post",
    "instagram.com": "Instagram profile or post",
    "x.com": "X profile or post",
    "twitter.com": "X/Twitter profile or post",
    "youtube.com": "YouTube channel or video",
}
ADDRESS_RE = re.compile(
    r"(\d{1,5}[ \t]+[\w .#&'-]{2,50}"
    r"(?:Street|St|Avenue|Ave|Boulevard|Blvd|Road|Rd|Drive|Dr|Lane|Ln|"
    r"Way|Court|Ct|Place|Pl|Highway|Hwy|Parkway|Pkwy|Circle|Cir|Trail|Trl)\.?)"
    r"(?:[ \t,]+(?:Suite|Ste|Unit|Bldg|Building|Floor|Fl|#)\.?[ \t]*[\w-]+)?"
    r"[ \t]*[,\n][ \t]*([\w][\w \t.'-]{1,38}?),[ \t]+([A-Za-z]{2})[ \t]+(\d{5}(?:-\d{4})?)",
    re.IGNORECASE,
)
LOCATION_PAGE_TERMS = (
    "location", "office", "facilit", "plant", "warehouse",
    "branch", "campus", "distribution", "contact", "address",
)


@dataclass
class Page:
    url: str
    title: str
    text: str
    links: list[str]
    feeds: list[str]
    html: str = ""


@dataclass
class Finding:
    intel_type: str
    title: str
    summary: str
    url: str
    source: str
    source_url: str
    relevance_score: float
    confidence: float
    sales_use: str
    published_at: str | None = None


_CONTACT_PAGE_PATHS = (
    "/contact", "/contact-us", "/about", "/about-us",
    "/team", "/our-team", "/leadership", "/staff", "/people", "/management",
)


def priority_seed_urls(base_url: str) -> list[str]:
    """Generate likely contact/team/leadership URL guesses for a given base URL."""
    parsed = urllib.parse.urlparse(base_url)
    base = urllib.parse.urlunparse(
        parsed._replace(path="", params="", query="", fragment="")
    ).rstrip("/")
    return [f"{base}{path}" for path in _CONTACT_PAGE_PATHS]


def fetch_sitemap_urls(base_url: str) -> list[str]:
    """Try to pull contact/team/leadership URLs from sitemap.xml.

    Returns at most 10 priority URLs, or an empty list when the sitemap is
    absent, unparseable, or contains no relevant paths.
    """
    parsed = urllib.parse.urlparse(base_url)
    base = urllib.parse.urlunparse(
        parsed._replace(path="", params="", query="", fragment="")
    ).rstrip("/")
    sitemap_url = f"{base}/sitemap.xml"
    try:
        body, _, _ = fetch(sitemap_url)
    except Exception:
        return []
    if not body.strip().startswith("<"):
        return []
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        return []
    urls: list[str] = []
    for tag in ("loc", "{http://www.sitemaps.org/schemas/sitemap/0.9}loc"):
        for loc in root.findall(f".//{tag}"):
            if loc.text:
                url = normalize_url(loc.text.strip())
                if url and should_follow(url):
                    urls.append(url)
    # Only return pages that look like contact/team/leadership pages
    priority_terms = ("contact", "team", "leadership", "staff", "people", "management", "about")
    priority = [u for u in urls if any(t in u.lower() for t in priority_terms)]
    return priority[:10]


def spider_companies(
    conn: sqlite3.Connection,
    company_ids: list[int],
    max_pages: int = 8,
    progress: Callable[[dict[str, Any]], None] | None = None,
    verbose: bool = False,
) -> tuple[int, int]:
    pages_seen = 0
    findings_added = 0
    total = len(company_ids)
    if verbose:
        print(f"Spider: {total} companies selected (oldest-run first)")
    for index, company_id in enumerate(company_ids, start=1):
        run_id = start_run(conn, company_id)
        try:
            company = conn.execute("SELECT * FROM companies WHERE id = ?", (company_id,)).fetchone()
            if not company or not company["website"]:
                if verbose:
                    name = company["name"] if company else f"id={company_id}"
                    print(f"[{index}/{total}] {name} — SKIP (no website)")
                finish_run(conn, run_id, "skipped", 0, 0, "Company has no website")
                if progress:
                    progress({"current": index, "total": total, "company_id": company_id, "status": "skipped"})
                continue

            if verbose:
                last_run_row = conn.execute(
                    "SELECT MAX(finished_at) AS last_run FROM spider_runs"
                    " WHERE company_id = ? AND status = 'completed' AND id != ?",
                    (company_id, run_id),
                ).fetchone()
                last_run = last_run_row["last_run"] if last_run_row else None
                last_str = f"last run {last_run}" if last_run else "never run"
                print(f"\n[{index}/{total}] {company['name']} ({last_str})")
                print(f"  website : {company['website']}")

            seen, added = spider_company(conn, company, max_pages, verbose=verbose)
            pages_seen += seen
            findings_added += added
            finish_run(conn, run_id, "completed", seen, added, None)
            if verbose:
                print(f"  result  : {seen} pages crawled, {added} findings stored")
            if progress:
                progress({
                    "current": index,
                    "total": total,
                    "company_id": company_id,
                    "company_name": company["name"],
                    "status": "completed",
                    "pages_seen": pages_seen,
                    "findings_added": findings_added,
                    "message": f"{seen} pages, {added} findings",
                })
        except Exception as exc:  # Spider should keep moving across companies.
            finish_run(conn, run_id, "failed", 0, 0, str(exc)[:500])
            if verbose:
                print(f"  ERROR   : {exc}")
            if progress:
                progress({
                    "current": index,
                    "total": total,
                    "company_id": company_id,
                    "status": "failed",
                    "message": str(exc)[:200],
                })
    if verbose:
        print(f"\nDone. Total: {pages_seen} pages, {findings_added} findings across {total} companies.")
    conn.commit()
    return pages_seen, findings_added


def spider_company(conn: sqlite3.Connection, company: sqlite3.Row, max_pages: int, verbose: bool = False) -> tuple[int, int]:
    seed = company["website"]
    if not seed:
        return 0, 0

    base_host = urllib.parse.urlparse(seed).netloc.lower().removeprefix("www.")

    # Seed the queue: homepage first, then any sitemap-discovered priority pages,
    # then heuristic guesses for common contact/team paths.
    sitemap_priority = fetch_sitemap_urls(seed)
    heuristic_priority = priority_seed_urls(seed)
    if verbose and sitemap_priority:
        print(f"  sitemap : {len(sitemap_priority)} priority URL(s) found")
    # Deduplicate while preserving order; sitemap URLs are higher confidence
    seen_seeds: set[str] = {seed}
    priority_seeds_list: list[str] = []
    for url in sitemap_priority + heuristic_priority:
        norm = normalize_url(url)
        if norm and norm not in seen_seeds:
            seen_seeds.add(norm)
            priority_seeds_list.append(norm)
    queue = [seed] + priority_seeds_list
    visited: set[str] = set()
    findings: list[Finding] = []
    pages: list[Page] = []
    pages_seen = 0

    while queue and pages_seen < max_pages:
        url = normalize_url(queue.pop(0))
        if not url or url in visited:
            continue
        visited.add(url)
        if pages_seen > 0:
            time.sleep(CRAWL_DELAY)
        try:
            if verbose:
                print(f"  fetch   : [{pages_seen + 1}/{max_pages}] {url}")
            page = fetch_page(url)
        except (urllib.error.URLError, TimeoutError, ValueError, UnicodeDecodeError) as exc:
            if verbose:
                print(f"  skip    : {url} — {exc}")
            continue

        pages_seen += 1
        pages.append(page)
        new_findings = findings_from_page(page)

        for feed_url in page.feeds[:3]:
            try:
                feed_findings = findings_from_feed(feed_url, page.url)
                new_findings.extend(feed_findings)
                if verbose and feed_findings:
                    print(f"  feed    : {feed_url} → {len(feed_findings)} item(s)")
            except (urllib.error.URLError, ET.ParseError, ValueError, UnicodeDecodeError):
                continue

        if verbose and new_findings:
            for f in new_findings[:4]:
                label = f.intel_type.replace("_", " ").title()
                print(f"  found   : [{label}] {f.title[:80]} (relevance {f.relevance_score:.0f})")
            if len(new_findings) > 4:
                print(f"            … +{len(new_findings) - 4} more")

        findings.extend(new_findings)

        for link in page.links:
            parsed = urllib.parse.urlparse(link)
            host = parsed.netloc.lower().removeprefix("www.")
            if host in SOCIAL_HOSTS:
                findings.append(social_finding(link, page.url))
                continue
            if host == base_host and link not in visited and should_follow(link):
                queue.append(link)

    if verbose:
        all_text = " ".join(p.text for p in pages)
        found_emails = sorted(set(EMAIL_RE.findall(all_text)))
        found_phones = sorted(set(PHONE_RE.findall(all_text)))
        if found_emails:
            print(f"  emails  : {', '.join(found_emails[:5])}{' ...' if len(found_emails) > 5 else ''}")
        if found_phones:
            print(f"  phones  : {', '.join(found_phones[:3])}{' ...' if len(found_phones) > 3 else ''}")

    added = 0
    for finding in dedupe_findings(findings):
        cursor = conn.execute(
            """
            INSERT OR IGNORE INTO company_intel (
                company_id, intel_type, title, summary, url, source, source_url,
                relevance_score, confidence, sales_use, published_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                company["id"],
                finding.intel_type,
                finding.title[:300],
                finding.summary[:1000] if finding.summary else None,
                finding.url,
                finding.source,
                finding.source_url,
                finding.relevance_score,
                finding.confidence,
                finding.sales_use,
                finding.published_at,
            ),
        )
        added += cursor.rowcount
    people_added = extract_people_from_pages(conn, company["id"], pages, verbose=verbose)
    added += people_added
    locations_added = extract_locations_from_pages(conn, company, pages, verbose=verbose)
    added += locations_added
    verify_and_improve_fields(conn, company["id"], pages, seed, verbose=verbose)
    score, score_grade = score_company(conn, company["id"])
    marketing_score, marketing_grade = score_marketing_readiness(conn, company["id"])
    conn.execute(
        """
        UPDATE companies
        SET quality_score = ?, quality_grade = ?,
            marketing_score = ?, marketing_grade = ?,
            updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """,
        (score, score_grade, marketing_score, marketing_grade, company["id"]),
    )
    return pages_seen, added


def extract_people_from_pages(conn: sqlite3.Connection, company_id: int, pages: list[Page], verbose: bool = False) -> int:
    people_added = 0
    for page in pages:
        if not is_people_page(page.url, page.title, page.text):
            continue
        if verbose:
            print(f"  people  : scanning {page.url}")
        for person in people_from_html(page.html if hasattr(page, "html") else "", page.text):
            executive_id = upsert_executive_person(
                conn,
                company_id,
                person["first_name"],
                person["last_name"],
                person.get("title"),
                person.get("email"),
                person.get("phone"),
                person.get("linkedin_url"),
                0.9 if person.get("email") or person.get("phone") else 0.76,
                "company_spider_people",
                page.url,
            )
            conn.execute(
                """
                INSERT INTO observations (company_id, field_name, field_value, confidence, source, source_url)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    company_id,
                    f"person:{executive_id}",
                    " | ".join(
                        str(value)
                        for value in (person["first_name"], person["last_name"], person.get("title"), person.get("email"), person.get("phone"))
                        if value
                    ),
                    0.9,
                    "company_spider_people",
                    page.url,
                ),
            )
            if verbose:
                name = f"{person['first_name']} {person['last_name']}".strip()
                extras = ", ".join(filter(None, [person.get("title"), person.get("email"), person.get("phone")]))
                print(f"            ↳ {name}{' — ' + extras if extras else ''}")
            people_added += 1
    return people_added


def is_people_page(url: str, title: str, text: str) -> bool:
    haystack = f"{url} {title} {text[:1000]}".lower()
    return any(term in haystack for term in ("leadership", "team", "staff", "people", "management", "about"))


def people_from_html(html: str, text: str) -> list[dict[str, str]]:
    people: list[dict[str, str]] = []
    blocks = re.findall(r'(?is)<div[^>]+class=["\'][^"\']*(?:leader|team|staff|bio|person)[^"\']*["\'][^>]*>.*?</div>\s*</div>', html)
    if not blocks:
        blocks = re.findall(r"(?is)<section[^>]*>.*?</section>|<article[^>]*>.*?</article>", html)
    for block in blocks:
        person = person_from_block(block)
        if person:
            people.append(person)
    return dedupe_people(people)


def person_from_block(block: str) -> dict[str, str] | None:
    block_text = strip_html(block)
    name_title = first_match(r'(?is)<(?:div|h[1-6]|span)[^>]+class=["\'][^"\']*(?:leaderName|name|person-name|team-name)[^"\']*["\'][^>]*>.*?<b[^>]*>(.*?)</b>', block)
    if not name_title:
        name_title = first_match(r'(?is)<(?:div|h[1-6]|span)[^>]+class=["\'][^"\']*(?:leaderName|name|person-name|team-name)[^"\']*["\'][^>]*>(.*?)</(?:div|h[1-6]|span)>', block)
    if not name_title:
        return None
    name_title = clean_text(strip_html(name_title))
    first, last, title = split_name_title(name_title)
    if not first or not last:
        return None
    email = first_email(block)
    phone = first_phone(block_text)
    linkedin = first_linkedin(block)
    return {
        "first_name": first,
        "last_name": last,
        "title": title or "",
        "email": email or "",
        "phone": phone or "",
        "linkedin_url": linkedin or "",
    }


def split_name_title(value: str) -> tuple[str | None, str | None, str | None]:
    text = clean_text(value)
    if "," in text:
        name, title = text.split(",", 1)
    else:
        name, title = text, ""
    parts = name.split()
    if len(parts) < 2:
        return None, None, None
    return parts[0], " ".join(parts[1:]), clean_text(title)


def first_email(text: str) -> str | None:
    mailto = first_match(r'(?is)mailto:([^"\'>\s]+)', text)
    if mailto:
        return mailto.split("?")[0]
    match = EMAIL_RE.search(strip_html(text))
    return match.group(0) if match else None


def first_phone(text: str) -> str | None:
    match = PHONE_RE.search(text)
    return match.group(0) if match else None


def first_linkedin(html: str) -> str | None:
    match = re.search(r'(?is)href=["\']([^"\']*linkedin\.com/in/[^"\']+)["\']', html)
    return normalize_url(match.group(1)) if match else None


def dedupe_people(people: list[dict[str, str]]) -> list[dict[str, str]]:
    by_name: dict[tuple[str, str], dict[str, str]] = {}
    for person in people:
        key = (person["first_name"].lower(), person["last_name"].lower())
        current = by_name.get(key)
        if not current:
            by_name[key] = person
            continue
        for field in ("title", "email", "phone", "linkedin_url"):
            if not current.get(field) and person.get(field):
                current[field] = person[field]
    return list(by_name.values())


def verify_and_improve_fields(conn: sqlite3.Connection, company_id: int, pages: list[Page], seed_url: str, verbose: bool = False) -> None:
    company = conn.execute("SELECT * FROM companies WHERE id = ?", (company_id,)).fetchone()
    if not company or not pages:
        return

    combined_text = " ".join(page.text for page in pages)
    combined_links = [link for page in pages for link in page.links]
    source_url = pages[0].url if pages else seed_url

    mark_verification(conn, company_id, "website", "verified", company["website"], 0.86, source_url, "Website loaded successfully.")
    promote_company_field(conn, company_id, "website", company["website"], 0.86, "company_spider_verification", source_url)

    emails = sorted(set(EMAIL_RE.findall(combined_text)))
    phones = sorted(set(PHONE_RE.findall(combined_text)))
    linkedin = first_social_link(combined_links, "linkedin.com")

    if company["email"]:
        visible_emails = {email.lower() for email in emails}
        if company["email"].lower() in visible_emails:
            promote_company_field(conn, company_id, "email", company["email"], 0.86, "company_spider_verification", source_url)
            mark_verification(conn, company_id, "email", "verified", company["email"], 0.86, source_url, "Verified against visible company pages.")
            if verbose:
                print(f"  verify  : email ✓ confirmed ({company['email']})")
        elif emails:
            value = emails[0]
            promote_company_field(conn, company_id, "email", value, 0.88, "company_spider_verification", source_url)
            mark_verification(
                conn, company_id, "email", "verified", value, 0.88, source_url,
                "Company site published a different email; promoted higher-confidence official-site value.",
            )
            if verbose:
                print(f"  verify  : email ↑ updated {company['email']} → {value}")
        else:
            mark_verification(conn, company_id, "email", "unverified", company["email"], 0.65, source_url, "Checked visible company pages.")
            if verbose:
                print(f"  verify  : email ? not found on site (keeping {company['email']})")
    elif emails:
        value = emails[0]
        promote_company_field(conn, company_id, "email", value, 0.88, "company_spider_verification", source_url)
        conn.execute(
            """
            INSERT INTO observations (company_id, field_name, field_value, confidence, source, source_url)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (company_id, "email", value, 0.68, "company_spider_verification", source_url),
        )
        mark_verification(conn, company_id, "email", "verified", value, 0.88, source_url, "Found on crawled company pages and promoted to official dataset.")
        if verbose:
            print(f"  verify  : email + discovered {value}")
    else:
        mark_verification(conn, company_id, "email", "verified_absent", None, 0.58, source_url, "No email found on crawled company pages.")
        if verbose:
            print(f"  verify  : email — not found on site")

    normalized_phones = {digits_only(phone) for phone in phones}
    if company["phone"]:
        if digits_only(company["phone"]) in normalized_phones:
            mark_verification(conn, company_id, "phone", "verified", company["phone"], 0.86, source_url, "Verified against visible company pages.")
            promote_company_field(conn, company_id, "phone", company["phone"], 0.86, "company_spider_verification", source_url)
            if verbose:
                print(f"  verify  : phone ✓ confirmed ({company['phone']})")
        elif phones:
            value = phones[0]
            promote_company_field(conn, company_id, "phone", value, 0.88, "company_spider_verification", source_url)
            mark_verification(
                conn, company_id, "phone", "verified", value, 0.88, source_url,
                "Company site published a different phone; promoted higher-confidence official-site value.",
            )
            if verbose:
                print(f"  verify  : phone ↑ updated {company['phone']} → {value}")
        else:
            mark_verification(conn, company_id, "phone", "unverified", company["phone"], 0.65, source_url, "Checked visible company pages.")
            if verbose:
                print(f"  verify  : phone ? not found on site (keeping {company['phone']})")
    elif phones:
        value = phones[0]
        promote_company_field(conn, company_id, "phone", value, 0.88, "company_spider_verification", source_url)
        conn.execute(
            """
            INSERT INTO observations (company_id, field_name, field_value, confidence, source, source_url)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (company_id, "phone", value, 0.68, "company_spider_verification", source_url),
        )
        mark_verification(conn, company_id, "phone", "verified", value, 0.88, source_url, "Found on crawled company pages and promoted to official dataset.")
        if verbose:
            print(f"  verify  : phone + discovered {value}")
    else:
        mark_verification(conn, company_id, "phone", "verified_absent", None, 0.58, source_url, "No phone found on crawled company pages.")
        if verbose:
            print(f"  verify  : phone — not found on site")

    if company["linkedin_url"]:
        status = "verified" if linkedin and normalize_url(company["linkedin_url"]) == normalize_url(linkedin) else "unverified"
        if status == "verified":
            promote_company_field(conn, company_id, "linkedin_url", company["linkedin_url"], 0.86, "company_spider_verification", source_url)
        mark_verification(conn, company_id, "linkedin_url", status, company["linkedin_url"], 0.86 if status == "verified" else 0.62, source_url, "Checked visible company links.")
        if verbose:
            symbol = "✓" if status == "verified" else "?"
            print(f"  verify  : linkedin {symbol} {status} ({company['linkedin_url'][:60]})")
    elif linkedin:
        promote_company_field(conn, company_id, "linkedin_url", linkedin, 0.88, "company_spider_verification", source_url)
        conn.execute(
            """
            INSERT INTO observations (company_id, field_name, field_value, confidence, source, source_url)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (company_id, "linkedin_url", linkedin, 0.68, "company_spider_verification", source_url),
        )
        mark_verification(conn, company_id, "linkedin_url", "verified", linkedin, 0.88, source_url, "Found on crawled company pages and promoted to official dataset.")
        if verbose:
            print(f"  verify  : linkedin + discovered {linkedin[:60]}")
    else:
        mark_verification(conn, company_id, "linkedin_url", "verified_absent", None, 0.58, source_url, "No LinkedIn link found on crawled company pages.")

    verify_and_improve_executive_contacts(conn, company_id, pages, source_url)


def verify_and_improve_executive_contacts(
    conn: sqlite3.Connection,
    company_id: int,
    pages: list[Page],
    source_url: str,
) -> None:
    executives = conn.execute(
        "SELECT * FROM executives WHERE company_id = ? ORDER BY slot, id",
        (company_id,),
    ).fetchall()
    if not executives:
        return

    page_blobs = [(page.url, f"{page.title} {page.text}") for page in pages]
    combined_text = " ".join(text for _, text in page_blobs)
    emails = sorted(set(EMAIL_RE.findall(combined_text)))
    phones = sorted(set(PHONE_RE.findall(combined_text)))
    domain = company_domain(conn, company_id)
    email_patterns = infer_email_patterns(emails, domain)

    for executive in executives:
        first = executive["first_name"] or ""
        last = executive["last_name"] or ""
        full_name = " ".join(part for part in (first, last) if part).strip()
        if not full_name:
            continue

        matched_email, email_confidence, email_source = best_executive_email(
            first,
            last,
            full_name,
            emails,
            page_blobs,
            domain,
            email_patterns,
        )
        if matched_email:
            promoted = promote_executive_field(
                conn,
                executive["id"],
                "email",
                matched_email,
                email_confidence,
                "company_spider_executive_contact",
                email_source or source_url,
            )
            if promoted:
                add_executive_contact_observation(conn, company_id, executive["id"], "executive_email", matched_email, email_confidence, email_source or source_url)

        matched_phone, phone_confidence, phone_source = best_executive_phone(full_name, phones, page_blobs)
        if matched_phone:
            promoted = promote_executive_field(
                conn,
                executive["id"],
                "direct_phone",
                matched_phone,
                phone_confidence,
                "company_spider_executive_contact",
                phone_source or source_url,
            )
            if promoted:
                add_executive_contact_observation(conn, company_id, executive["id"], "executive_direct_phone", matched_phone, phone_confidence, phone_source or source_url)


def best_executive_email(
    first: str,
    last: str,
    full_name: str,
    emails: list[str],
    page_blobs: list[tuple[str, str]],
    domain: str | None,
    email_patterns: set[str],
) -> tuple[str | None, float, str | None]:
    first_l = first.lower()
    last_l = last.lower()
    candidates = []
    for email in emails:
        local, _, email_domain = email.lower().partition("@")
        if domain and email_domain != domain:
            continue
        confidence = 0.0
        if first_l and last_l and local in {
            f"{first_l}.{last_l}",
            f"{first_l}{last_l}",
            f"{first_l[0]}{last_l}",
            f"{first_l}_{last_l}",
            f"{last_l}.{first_l}",
            f"{last_l}{first_l[0]}",
            f"{last_l}_{first_l}",
        }:
            confidence = 0.92
        elif first_l and last_l and first_l in local and last_l in local:
            confidence = 0.86
        elif page_has_name_near_value(page_blobs, full_name, email):
            confidence = 0.9
        if confidence:
            candidates.append((email, confidence, source_for_value(page_blobs, email)))

    if candidates:
        return sorted(candidates, key=lambda item: item[1], reverse=True)[0]

    if domain and first_l and last_l and full_name.lower() in " ".join(text.lower() for _, text in page_blobs):
        pattern = strongest_pattern(email_patterns)
        if pattern:
            inferred = pattern.format(first=first_l, last=last_l, fi=first_l[:1], li=last_l[:1], domain=domain)
            return inferred, 0.62, source_for_name(page_blobs, full_name)
    return None, 0.0, None


def best_executive_phone(
    full_name: str,
    phones: list[str],
    page_blobs: list[tuple[str, str]],
) -> tuple[str | None, float, str | None]:
    candidates = []
    for phone in phones:
        if page_has_name_near_value(page_blobs, full_name, phone):
            candidates.append((phone, 0.86, source_for_value(page_blobs, phone)))
    if candidates:
        return candidates[0]
    return None, 0.0, None


def infer_email_patterns(emails: list[str], domain: str | None) -> set[str]:
    if not domain:
        return set()
    patterns = set()
    for email in emails:
        local, _, email_domain = email.lower().partition("@")
        if email_domain != domain:
            continue
        if "." in local:
            # Could be first.last or last.first — register both so we try both
            patterns.add("{first}.{last}@{domain}")
            patterns.add("{last}.{first}@{domain}")
        elif "_" in local:
            patterns.add("{first}_{last}@{domain}")
            patterns.add("{last}_{first}@{domain}")
        elif len(local) > 2:
            patterns.add("{fi}{last}@{domain}")
            # Also try last+first-initial if local is long enough to be a last name
            if len(local) > 4:
                patterns.add("{last}{fi}@{domain}")
    return patterns


def strongest_pattern(patterns: set[str]) -> str | None:
    for pattern in (
        "{first}.{last}@{domain}",
        "{fi}{last}@{domain}",
        "{last}.{first}@{domain}",
        "{last}{fi}@{domain}",
        "{first}_{last}@{domain}",
        "{last}_{first}@{domain}",
    ):
        if pattern in patterns:
            return pattern
    return None


def page_has_name_near_value(page_blobs: list[tuple[str, str]], full_name: str, value: str, window: int = 280) -> bool:
    name = full_name.lower()
    needle = value.lower()
    for _, text in page_blobs:
        lowered = text.lower()
        name_index = lowered.find(name)
        value_index = lowered.find(needle)
        if name_index >= 0 and value_index >= 0 and abs(name_index - value_index) <= window:
            return True
    return False


def source_for_value(page_blobs: list[tuple[str, str]], value: str) -> str | None:
    needle = value.lower()
    for url, text in page_blobs:
        if needle in text.lower():
            return url
    return None


def source_for_name(page_blobs: list[tuple[str, str]], full_name: str) -> str | None:
    needle = full_name.lower()
    for url, text in page_blobs:
        if needle in text.lower():
            return url
    return None


def company_domain(conn: sqlite3.Connection, company_id: int) -> str | None:
    row = conn.execute("SELECT website FROM companies WHERE id = ?", (company_id,)).fetchone()
    if not row or not row["website"]:
        return None
    host = urllib.parse.urlparse(row["website"]).netloc.lower().removeprefix("www.")
    return host or None


def add_executive_contact_observation(
    conn: sqlite3.Connection,
    company_id: int,
    executive_id: int,
    field_name: str,
    value: str,
    confidence: float,
    source_url: str,
) -> None:
    conn.execute(
        """
        INSERT INTO observations (company_id, field_name, field_value, confidence, source, source_url)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (company_id, f"{field_name}:{executive_id}", value, confidence, "company_spider_executive_contact", source_url),
    )


def mark_verification(
    conn: sqlite3.Connection,
    company_id: int,
    field_name: str,
    status: str,
    field_value: str | None,
    confidence: float,
    source_url: str | None,
    note: str,
) -> None:
    conn.execute(
        """
        INSERT INTO field_verifications (
            company_id, field_name, status, field_value, confidence, source, source_url, note
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(company_id, field_name, source) DO UPDATE SET
            status = excluded.status,
            field_value = excluded.field_value,
            confidence = excluded.confidence,
            source_url = excluded.source_url,
            checked_at = CURRENT_TIMESTAMP,
            note = excluded.note
        """,
        (company_id, field_name, status, field_value, confidence, "company_spider_verification", source_url, note),
    )


def first_social_link(links: list[str], host_fragment: str) -> str | None:
    for link in links:
        if host_fragment in urllib.parse.urlparse(link).netloc.lower():
            return link
    return None


def digits_only(value: str | None) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())


def fetch_page(url: str, verify_tls: bool = True) -> Page:
    body, final_url, content_type = fetch(url, verify_tls)
    if "text/html" not in content_type and "text/plain" not in content_type:
        raise ValueError(f"Unsupported content type: {content_type}")
    title = first_match(r"(?is)<title[^>]*>(.*?)</title>", body) or final_url
    text = strip_html(body)
    links = extract_links(body, final_url)
    feeds = extract_feeds(body, final_url)
    return Page(final_url, clean_text(title), text, links, feeds, body)


def findings_from_page(page: Page) -> list[Finding]:
    relevance = relevance_score(f"{page.title} {page.text}")
    intel_type = classify(page.url, page.title, page.text)
    findings = [
        Finding(
            intel_type=intel_type,
            title=page.title or page.url,
            summary=page.text[:500],
            url=page.url,
            source="company_spider",
            source_url=page.url,
            relevance_score=relevance,
            confidence=0.65 if intel_type == "company_page" else 0.72,
            sales_use=sales_use_for(intel_type),
        )
    ]
    return findings


def findings_from_feed(feed_url: str, source_url: str) -> list[Finding]:
    body, final_url, content_type = fetch(feed_url)
    if "xml" not in content_type and "rss" not in content_type and "atom" not in content_type:
        if not body.lstrip().startswith("<"):
            raise ValueError(f"Unsupported feed content type: {content_type}")
    root = ET.fromstring(body)
    findings: list[Finding] = []
    for item in root.findall(".//item")[:15]:
        title = node_text(item, "title") or "Untitled update"
        link = node_text(item, "link") or final_url
        summary = node_text(item, "description") or node_text(item, "summary") or ""
        published = node_text(item, "pubDate")
        findings.append(
            Finding(
                intel_type=classify(link, title, summary),
                title=clean_text(title),
                summary=clean_text(strip_html(summary))[:700],
                url=normalize_url(link) or link,
                source="rss_feed",
                source_url=final_url or source_url,
                relevance_score=relevance_score(f"{title} {summary}") + 8,
                confidence=0.78,
                sales_use=sales_use_for(classify(link, title, summary)),
                published_at=published,
            )
        )
    for entry in root.findall(".//{http://www.w3.org/2005/Atom}entry")[:15]:
        title = child_text(entry, "{http://www.w3.org/2005/Atom}title") or "Untitled update"
        link_node = entry.find("{http://www.w3.org/2005/Atom}link")
        link = link_node.attrib.get("href") if link_node is not None else final_url
        summary = child_text(entry, "{http://www.w3.org/2005/Atom}summary") or ""
        published = child_text(entry, "{http://www.w3.org/2005/Atom}updated")
        findings.append(
            Finding(
                intel_type=classify(link or "", title, summary),
                title=clean_text(title),
                summary=clean_text(strip_html(summary))[:700],
                url=normalize_url(link or final_url) or final_url,
                source="atom_feed",
                source_url=final_url or source_url,
                relevance_score=relevance_score(f"{title} {summary}") + 8,
                confidence=0.78,
                sales_use=sales_use_for(classify(link or "", title, summary)),
                published_at=published,
            )
        )
    return findings


def social_finding(url: str, source_url: str) -> Finding:
    host = urllib.parse.urlparse(url).netloc.lower().removeprefix("www.")
    title = SOCIAL_HOSTS.get(host, "Social profile or post")
    return Finding(
        intel_type="social",
        title=title,
        summary=f"Discovered social media link from {source_url}.",
        url=url,
        source="company_spider",
        source_url=source_url,
        relevance_score=52,
        confidence=0.7,
        sales_use="Review before outreach for recent positioning, announcements, and active channels.",
    )


def fetch(url: str, verify_tls: bool = True) -> tuple[str, str, str]:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; BusinessIntelBuilder/0.1; +local sales research tool)",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,text/plain;q=0.8,*/*;q=0.5",
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    context = None if verify_tls else ssl._create_unverified_context()
    response = urllib.request.urlopen(request, timeout=10, context=context)
    with response:
        content_type = response.headers.get("content-type", "")
        final_url = response.geturl()
        body = response.read(MAX_BYTES).decode("utf-8", errors="replace")
        return body, final_url, content_type


def extract_links(html: str, base_url: str) -> list[str]:
    links = []
    for href in re.findall(r"""(?is)<a\s+[^>]*href=["']([^"']+)["']""", html):
        if is_ignored_href(href):
            continue
        url = normalize_url(urllib.parse.urljoin(base_url, href))
        if url:
            links.append(url)
    return sorted(set(links))


def is_ignored_href(href: str) -> bool:
    lowered = href.strip().lower()
    if lowered.startswith(("mailto:", "tel:", "javascript:", "#")):
        return True
    parsed = urllib.parse.urlparse(href)
    if "@" in parsed.path or "@" in parsed.query:
        return True
    template_markers = ("{{", "}}", "{%", "%}", "${", "<%", "%>")
    return any(marker in href for marker in template_markers)


def extract_feeds(html: str, base_url: str) -> list[str]:
    feeds = []
    for tag in re.findall(r"(?is)<link\s+[^>]+>", html):
        if not re.search(r"(?i)(rss|atom|application/xml|application/feed)", tag):
            continue
        href = first_match(r"""(?is)href=["']([^"']+)["']""", tag)
        if href:
            url = normalize_url(urllib.parse.urljoin(base_url, href))
            if url:
                feeds.append(url)
    return sorted(set(feeds))


def should_follow(url: str) -> bool:
    lowered = url.lower()
    allow_terms = (
        "about",
        "news",
        "press",
        "blog",
        "insight",
        "resource",
        "case",
        "customer",
        "career",
        "job",
        "team",
        "contact",
        "location",
        "office",
        "facilit",
        "plant",
        "warehouse",
        "branch",
        "campus",
        "distribution",
    )
    block_terms = (".pdf", ".jpg", ".png", ".gif", ".zip", "/cart", "/checkout", "/privacy", "/terms")
    return any(term in lowered for term in allow_terms) and not any(term in lowered for term in block_terms)


def classify(url: str, title: str, text: str) -> str:
    haystack = f"{url} {title} {text}".lower()
    if any(term in haystack for term in ("career", "jobs", "hiring", "open roles")):
        return "hiring"
    if any(term in haystack for term in ("press", "news", "blog", "announcement", "insight")):
        return "news"
    if any(term in haystack for term in ("case study", "customer story", "testimonial")):
        return "customer_signal"
    if any(term in haystack for term in ("funding", "raised", "acquisition", "expansion", "partnership", "launch")):
        return "buying_signal"
    return "company_page"


def relevance_score(text: str) -> float:
    lowered = text.lower()
    score = 30.0
    for keyword, weight in KEYWORD_WEIGHTS.items():
        if keyword in lowered:
            score += weight
    return min(100.0, round(score, 1))


def sales_use_for(intel_type: str) -> str:
    return {
        "buying_signal": "Prioritize for outreach; this may indicate budget, growth, or strategic change.",
        "hiring": "Use hiring activity to infer growth areas, pain points, and possible timing.",
        "news": "Use recent announcements to personalize outreach and understand current priorities.",
        "customer_signal": "Use customer stories to understand segments, proof points, and positioning.",
        "social": "Review for recent posts, messaging, decision-maker clues, and active channels.",
        "company_page": "Use as background context for positioning, products, and language.",
    }.get(intel_type, "Review for sales context.")


def dedupe_findings(findings: list[Finding]) -> list[Finding]:
    by_key: dict[tuple[str, str], Finding] = {}
    for finding in findings:
        key = (finding.intel_type, finding.url)
        current = by_key.get(key)
        if not current or finding.relevance_score > current.relevance_score:
            by_key[key] = finding
    return sorted(by_key.values(), key=lambda item: item.relevance_score, reverse=True)


def normalize_url(value: str | None) -> str | None:
    if not value:
        return None
    if any(marker in value for marker in ("{{", "}}", "{%", "%}", "${", "<%", "%>")):
        return None
    parsed = urllib.parse.urlparse(value.strip())
    if parsed.scheme not in ("http", "https"):
        return None
    if "@" in parsed.path or "@" in parsed.query:
        return None
    cleaned = parsed._replace(netloc=parsed.netloc.lower(), fragment="")
    return urllib.parse.urlunparse(cleaned).rstrip("/")


def strip_html(html: str) -> str:
    html = re.sub(r"(?is)<script.*?</script>|<style.*?</style>|<noscript.*?</noscript>", " ", html)
    html = re.sub(r"(?s)<[^>]+>", " ", html)
    return clean_text(unescape(html))


def clean_text(value: str) -> str:
    return re.sub(r"\s+", " ", unescape(value)).strip()


def first_match(pattern: str, text: str) -> str | None:
    match = re.search(pattern, text)
    return clean_text(match.group(1)) if match else None


def node_text(item: ET.Element, tag: str) -> str | None:
    node = item.find(tag)
    return clean_text(node.text or "") if node is not None and node.text else None


def child_text(item: ET.Element, tag: str) -> str | None:
    node = item.find(tag)
    return clean_text(node.text or "") if node is not None and node.text else None


def extract_locations_from_pages(conn: sqlite3.Connection, company: sqlite3.Row, pages: list[Page], verbose: bool = False) -> int:
    """Create child company records for additional offices/locations found on company pages."""
    location_pages = [p for p in pages if _is_location_page(p.url, p.title)]
    if not location_pages:
        return 0

    primary_loc = conn.execute(
        "SELECT city, state, postal_code FROM locations WHERE company_id = ? ORDER BY confidence DESC LIMIT 1",
        (company["id"],),
    ).fetchone()
    seen_keys: set[tuple] = {_address_key(
        primary_loc["city"] if primary_loc else None,
        primary_loc["state"] if primary_loc else None,
        primary_loc["postal_code"] if primary_loc else None,
    )}

    added = 0
    source = f"company_spider_location:{company['id']}"

    for page in location_pages:
        for match in ADDRESS_RE.finditer(page.text):
            street = match.group(1).strip().rstrip(",")
            city = match.group(2).strip().rstrip(",")
            state = match.group(3).upper()
            postal = match.group(4)

            key = _address_key(city, state, postal)
            if key in seen_keys:
                continue
            seen_keys.add(key)

            child_name = f"{company['name']} - {city}"
            row = {
                "name": child_name,
                "website": company["website"],
                "naics_code": company["primary_naics"],
                "naics_title": company["naics_title"],
                "phone": company["phone"],
                "email": company["email"],
                "linkedin_url": company["linkedin_url"],
                "street": street,
                "city": city,
                "state": state,
                "postal_code": postal,
                "country": "US",
            }
            if verbose:
                print(f"  location: + {street}, {city}, {state} {postal} (from {page.url})")
            child_id = upsert_company(conn, row, source)
            _copy_naics_to_child(conn, company["id"], child_id, source)
            _copy_sic_to_child(conn, company["id"], child_id, source)
            _copy_profile_to_child(conn, company["id"], child_id, source)
            conn.execute(
                """
                INSERT INTO observations (company_id, field_name, field_value, confidence, source, source_url)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (child_id, "parent_company_id", str(company["id"]), 0.9, source, page.url),
            )
            child_score, child_grade = score_company(conn, child_id)
            child_mkt, child_mkt_grade = score_marketing_readiness(conn, child_id)
            conn.execute(
                """
                UPDATE companies
                SET quality_score = ?, quality_grade = ?,
                    marketing_score = ?, marketing_grade = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (child_score, child_grade, child_mkt, child_mkt_grade, child_id),
            )
            added += 1

    return added


def _is_location_page(url: str, title: str) -> bool:
    haystack = f"{url} {title}".lower()
    return any(term in haystack for term in LOCATION_PAGE_TERMS)


def _address_key(city: str | None, state: str | None, postal: str | None) -> tuple:
    return (
        (city or "").lower().strip(),
        (state or "").upper().strip(),
        (postal or "")[:5].strip(),
    )


def _copy_profile_to_child(conn: sqlite3.Connection, parent_id: int, child_id: int, source: str) -> None:
    profile = conn.execute("SELECT * FROM company_profiles WHERE company_id = ?", (parent_id,)).fetchone()
    if not profile:
        return
    d = {k: profile[k] for k in profile.keys() if k not in ("company_id", "updated_at")}
    col_list = "company_id, " + ", ".join(d.keys())
    placeholders = ", ".join(["?"] * (1 + len(d)))
    updates = ", ".join(f"{c} = COALESCE(excluded.{c}, {c})" for c in d.keys())
    conn.execute(
        f"INSERT INTO company_profiles ({col_list}) VALUES ({placeholders}) "
        f"ON CONFLICT(company_id) DO UPDATE SET {updates}, updated_at = CURRENT_TIMESTAMP",
        (child_id, *d.values()),
    )


def _copy_naics_to_child(conn: sqlite3.Connection, parent_id: int, child_id: int, source: str) -> None:
    for row in conn.execute("SELECT * FROM company_naics WHERE company_id = ?", (parent_id,)).fetchall():
        conn.execute(
            """
            INSERT OR IGNORE INTO company_naics (company_id, naics_code, title, confidence, source)
            VALUES (?, ?, ?, ?, ?)
            """,
            (child_id, row["naics_code"], row["title"], round(row["confidence"] * 0.9, 3), source),
        )


def _copy_sic_to_child(conn: sqlite3.Connection, parent_id: int, child_id: int, source: str) -> None:
    for row in conn.execute("SELECT * FROM company_sic WHERE company_id = ?", (parent_id,)).fetchall():
        conn.execute(
            """
            INSERT OR IGNORE INTO company_sic (company_id, sic_code, title, slot, confidence, source)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (child_id, row["sic_code"], row["title"], row["slot"], round(row["confidence"] * 0.9, 3), source),
        )


def start_run(conn: sqlite3.Connection, company_id: int) -> int:
    cursor = conn.execute(
        "INSERT INTO spider_runs (company_id, status) VALUES (?, ?)",
        (company_id, "running"),
    )
    conn.commit()
    return int(cursor.lastrowid)


def finish_run(
    conn: sqlite3.Connection,
    run_id: int,
    status: str,
    pages_seen: int,
    findings_added: int,
    message: str | None,
) -> None:
    conn.execute(
        """
        UPDATE spider_runs
        SET status = ?, pages_seen = ?, findings_added = ?, message = ?, finished_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """,
        (status, pages_seen, findings_added, message, run_id),
    )
    conn.commit()
