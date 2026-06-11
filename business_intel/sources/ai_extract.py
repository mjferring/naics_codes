from __future__ import annotations

import json
import os
import ssl
import sqlite3
import time
import http.client
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable

from business_intel.db import BAD_HOST_FRAGMENTS, clean_url, empty_to_none, promote_company_field, upsert_executive_person
from business_intel.quality import score_company, score_marketing_readiness
from business_intel.sources.spider import fetch_page, normalize_url, should_follow

OLLAMA_URL = "http://localhost:11434/v1/chat/completions"
DEFAULT_MODEL = os.environ.get("BUSINESS_INTEL_AI_MODEL", "gemma4:12b")
MAX_PAGE_CHARS = 4000
FETCH_ERRORS = (
    urllib.error.URLError,
    TimeoutError,
    ValueError,
    UnicodeDecodeError,
    OSError,
    http.client.HTTPException,
)

# URL path terms that indicate contact/team/leadership pages — visited first
# so executive emails are discovered before lower-value pages consume the budget.
_CONTACT_PRIORITY_TERMS = ("contact", "team", "staff", "leadership", "people", "management", "about")


def _is_contact_priority(url: str) -> bool:
    lowered = url.lower()
    return any(term in lowered for term in _CONTACT_PRIORITY_TERMS)


def _call_ollama_api(payload: dict[str, Any], timeout: int = 90, max_retries: int = 3) -> dict[str, Any]:
    """POST to the local Ollama chat completions endpoint with exponential-backoff retry."""
    messages = []
    if payload.get("instructions"):
        messages.append({"role": "system", "content": payload["instructions"]})
    if payload.get("input"):
        messages.append({"role": "user", "content": payload["input"]})

    ollama_payload: dict[str, Any] = {
        "model": payload.get("model", DEFAULT_MODEL),
        "messages": messages,
        "stream": False,
    }
    fmt = (payload.get("text") or {}).get("format") or {}
    if fmt.get("type") == "json_schema" and fmt.get("schema"):
        ollama_payload["format"] = fmt["schema"]
    if payload.get("max_output_tokens"):
        ollama_payload["options"] = {"num_predict": payload["max_output_tokens"]}

    last_exc: Exception | None = None
    for attempt in range(max_retries):
        request = urllib.request.Request(
            OLLAMA_URL,
            data=json.dumps(ollama_payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 500, 502, 503, 504) and attempt < max_retries - 1:
                last_exc = exc
                time.sleep(2 ** attempt)
                continue
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Ollama API request failed: {exc.code} {detail[:500]}") from exc
        except urllib.error.URLError as exc:
            if attempt < max_retries - 1:
                last_exc = exc
                time.sleep(2 ** attempt)
                continue
            raise
    raise RuntimeError(f"Ollama API failed after {max_retries} attempts: {last_exc}")


@dataclass
class AiPage:
    url: str
    title: str
    text: str


EXTRACTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["company_fields", "locations", "executives", "intel", "conflicts", "notes"],
    "properties": {
        "company_fields": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["field", "value", "confidence", "source_url", "evidence", "recommendation"],
                "properties": {
                    "field": {
                        "type": "string",
                        "enum": ["website", "phone", "email", "linkedin_url", "primary_naics", "naics_title"],
                    },
                    "value": {"type": "string"},
                    "confidence": {"type": "number"},
                    "source_url": {"type": "string"},
                    "evidence": {"type": "string"},
                    "recommendation": {"type": "string", "enum": ["promote", "review", "ignore"]},
                },
            },
        },
        "locations": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "street",
                    "city",
                    "state",
                    "postal_code",
                    "country",
                    "confidence",
                    "source_url",
                    "evidence",
                    "recommendation",
                ],
                "properties": {
                    "street": {"type": "string"},
                    "city": {"type": "string"},
                    "state": {"type": "string"},
                    "postal_code": {"type": "string"},
                    "country": {"type": "string"},
                    "confidence": {"type": "number"},
                    "source_url": {"type": "string"},
                    "evidence": {"type": "string"},
                    "recommendation": {"type": "string", "enum": ["promote", "review", "ignore"]},
                },
            },
        },
        "executives": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "first_name",
                    "last_name",
                    "title",
                    "email",
                    "direct_phone",
                    "linkedin_url",
                    "confidence",
                    "source_url",
                    "evidence",
                    "recommendation",
                ],
                "properties": {
                    "first_name": {"type": "string"},
                    "last_name": {"type": "string"},
                    "title": {"type": "string"},
                    "email": {"type": "string"},
                    "direct_phone": {"type": "string"},
                    "linkedin_url": {"type": "string"},
                    "confidence": {"type": "number"},
                    "source_url": {"type": "string"},
                    "evidence": {"type": "string"},
                    "recommendation": {"type": "string", "enum": ["promote", "review", "ignore"]},
                },
            },
        },
        "intel": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "intel_type",
                    "title",
                    "summary",
                    "relevance_score",
                    "confidence",
                    "source_url",
                    "sales_use",
                    "recommendation",
                ],
                "properties": {
                    "intel_type": {
                        "type": "string",
                        "enum": ["buying_signal", "news", "hiring", "customer_signal", "social", "company_page"],
                    },
                    "title": {"type": "string"},
                    "summary": {"type": "string"},
                    "relevance_score": {"type": "number"},
                    "confidence": {"type": "number"},
                    "source_url": {"type": "string"},
                    "sales_use": {"type": "string"},
                    "recommendation": {"type": "string", "enum": ["promote", "review", "ignore"]},
                },
            },
        },
        "conflicts": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["field", "existing_value", "candidate_value", "reason", "source_url"],
                "properties": {
                    "field": {"type": "string"},
                    "existing_value": {"type": "string"},
                    "candidate_value": {"type": "string"},
                    "reason": {"type": "string"},
                    "source_url": {"type": "string"},
                },
            },
        },
        "notes": {"type": "string"},
    },
}


def ai_extract_companies(
    conn: sqlite3.Connection,
    company_ids: list[int],
    *,
    model: str = DEFAULT_MODEL,
    max_pages: int = 5,
    promote: bool = False,
    verbose: bool = False,
    allow_insecure_tls: bool = False,
    progress: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[int, int, int]:
    checked = 0
    pages_seen = 0
    candidates_added = 0
    total = len(company_ids)
    if verbose:
        print(f"AI Extract: {total} companies selected (oldest-run first)")
    for index, company_id in enumerate(company_ids, start=1):
        pages: list[AiPage] = []
        company = conn.execute("SELECT * FROM companies WHERE id = ?", (company_id,)).fetchone()
        if not company or not company["website"]:
            if verbose:
                name = company["name"] if company else f"id={company_id}"
                print(f"\n[{index}/{total}] {name} — SKIP (no website)")
            if progress:
                progress({"current": index, "total": total, "company_id": company_id, "status": "skipped"})
            continue
        checked += 1
        run_id = start_run(conn, company_id, model)
        if verbose:
            print(f"\n[{index}/{total}] {company['name']}")
            print(f"  website : {company['website']}")
        try:
            pages, crawl_errors = collect_pages(company["website"], max_pages, allow_insecure_tls, verbose=verbose)
            pages_seen += len(pages)
            if verbose and crawl_errors:
                for err in crawl_errors[:3]:
                    print(f"  skip    : {err}")
            if not pages:
                if verbose:
                    print(f"  result  : SKIP — no pages could be fetched")
                finish_run(conn, run_id, "skipped", 0, 0, None, None, "No website pages could be fetched")
                if progress:
                    progress(
                        {
                            "current": index,
                            "total": total,
                            "company_id": company_id,
                            "company_name": company["name"],
                            "status": "skipped",
                            "pages_seen": pages_seen,
                            "candidates_added": candidates_added,
                            "message": "No website pages could be fetched",
                        }
                    )
                continue
            extraction, usage = extract_with_ollama(company, pages, model, verbose=verbose)
            added = store_candidates(conn, run_id, company_id, extraction)
            candidates_added += added
            promoted = promote_candidates(conn, company_id, extraction) if promote else 0
            if verbose:
                _print_extraction_results(extraction, added, promoted, promote)
            finish_run(
                conn,
                run_id,
                "completed",
                len(pages),
                added,
                usage.get("input_tokens"),
                usage.get("output_tokens"),
                f"Promoted {promoted} candidates" if promote else "Stored candidates for review",
            )
            if progress:
                progress(
                    {
                        "current": index,
                        "total": total,
                        "company_id": company_id,
                        "company_name": company["name"],
                        "status": "completed",
                        "pages_seen": pages_seen,
                        "candidates_added": candidates_added,
                        "message": f"Promoted {promoted} candidates" if promote else "Stored candidates for review",
                    }
                )
        except Exception as exc:
            if verbose:
                print(f"  ERROR   : AI extraction failed after {len(pages)} page(s): {exc}")
            finish_run(conn, run_id, "failed", len(pages), 0, None, None, str(exc)[:500])
            if progress:
                progress(
                    {
                        "current": index,
                        "total": total,
                        "company_id": company_id,
                        "company_name": company["name"],
                        "status": "failed",
                        "pages_seen": pages_seen,
                        "candidates_added": candidates_added,
                        "message": str(exc)[:200],
                    }
                )
    if verbose:
        print(f"\nDone. Checked {checked} companies, read {pages_seen} pages, stored {candidates_added} candidates.")
    conn.commit()
    return checked, pages_seen, candidates_added


def _print_extraction_results(extraction: dict[str, Any], stored: int, promoted: int, promote_mode: bool) -> None:
    fields = extraction.get("company_fields", [])
    execs = extraction.get("executives", [])
    locations = extraction.get("locations", [])
    intel = extraction.get("intel", [])
    conflicts = extraction.get("conflicts", [])

    for f in fields:
        rec = f.get("recommendation", "review")
        arrow = "→ promote" if rec == "promote" else f"→ {rec}"
        print(f"  field   : {f.get('field')} = {str(f.get('value', ''))[:60]!r}  conf={f.get('confidence', 0):.2f}  {arrow}")

    for e in execs:
        name = f"{e.get('first_name', '')} {e.get('last_name', '')}".strip()
        email = e.get("email") or ""
        title = e.get("title") or ""
        rec = e.get("recommendation", "review")
        details = "  |  ".join(filter(None, [title, email]))
        print(f"  exec    : {name}{' — ' + details if details else ''}  conf={e.get('confidence', 0):.2f}  → {rec}")

    for loc in locations:
        addr = ", ".join(filter(None, [loc.get("street"), loc.get("city"), loc.get("state"), loc.get("postal_code")]))
        print(f"  location: {addr}  conf={loc.get('confidence', 0):.2f}  → {loc.get('recommendation', 'review')}")

    if intel:
        types = ", ".join(f"{i.get('intel_type', '?')} ({i.get('relevance_score', 0):.0f})" for i in intel[:4])
        suffix = f" +{len(intel)-4} more" if len(intel) > 4 else ""
        print(f"  intel   : {len(intel)} item(s) — {types}{suffix}")

    if conflicts:
        for c in conflicts:
            print(f"  conflict: {c.get('field')} existing={c.get('existing_value')!r} vs new={c.get('candidate_value')!r}")

    promote_tag = f", {promoted} promoted" if promote_mode else ""
    print(f"  result  : {stored} candidate(s) stored{promote_tag}")


def collect_pages(
    seed_url: str,
    max_pages: int,
    allow_insecure_tls: bool = False,
    verbose: bool = False,
) -> tuple[list[AiPage], list[str]]:
    seed = clean_url(seed_url)
    if not seed:
        return [], ["Website URL is empty or invalid"]
    seed = canonical_url(seed) or seed
    base_host = urllib.parse.urlparse(seed).netloc.lower().removeprefix("www.")
    if is_bad_host(base_host):
        return [], [f"Stored website host is not a company-owned site: {base_host}"]
    queue = [seed]
    visited: set[str] = set()
    pages: list[AiPage] = []
    errors: list[str] = []
    while queue and len(pages) < max_pages:
        raw_url = queue.pop(0)
        url = normalize_url(raw_url) or origin_url(raw_url)
        if not url or url in visited:
            continue
        visited.add(url)
        if verbose:
            print(f"  fetch   : [{len(pages) + 1}/{max_pages}] {url}", end="", flush=True)
        page, fetch_errors = fetch_page_with_scheme_fallbacks(url, visited, allow_insecure_tls)
        if not page:
            errors.append("; ".join(fetch_errors))
            if verbose:
                print(f" ✗ {fetch_errors[0][:60] if fetch_errors else 'failed'}")
            continue
        pages.append(AiPage(page.url, page.title, page.text[:MAX_PAGE_CHARS]))
        if verbose:
            chars = len(page.text[:MAX_PAGE_CHARS])
            print(f" ✓ {chars:,} chars — {page.title[:50]}")
        for link in page.links:
            parsed = urllib.parse.urlparse(link)
            host = parsed.netloc.lower().removeprefix("www.")
            if host == base_host and link not in visited and should_follow(link):
                # Contact/team/leadership pages are most likely to have executive
                # emails — prepend them so they are visited before page budget runs out.
                if _is_contact_priority(link):
                    queue.insert(0, link)
                else:
                    queue.append(link)
    return pages, errors


def fetch_page_with_scheme_fallbacks(url: str, visited: set[str], allow_insecure_tls: bool):
    errors = []
    for candidate in scheme_candidates(url):
        if candidate in visited and candidate != url:
            continue
        try:
            page = fetch_page(candidate, verify_tls=not allow_insecure_tls)
            visited.add(candidate)
            return page, errors
        except FETCH_ERRORS as exc:
            errors.append(f"{candidate}: {short_error(exc)}")
    return None, errors


def scheme_candidates(url: str) -> list[str]:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return [url]

    parsed = parsed._replace(netloc=parsed.netloc.lower())
    host = parsed.netloc
    host_variants = [host]
    if host.lower().startswith("www."):
        host_variants.append(host[4:])
    elif should_try_www(host):
        host_variants.append(f"www.{host}")

    unsafe_path = "@" in parsed.path or "@" in parsed.query
    paths = [""] if unsafe_path else [parsed.path or ""]
    if not unsafe_path and parsed.path and parsed.path != "/":
        paths.append("")

    scheme_variants = ["https", "http"]
    candidates = []
    for scheme in scheme_variants:
        for host_variant in host_variants:
            for path in paths:
                candidate = urllib.parse.urlunparse(
                    parsed._replace(scheme=scheme, netloc=host_variant, path=path, params="", query="")
                ).rstrip("/")
                if candidate not in candidates:
                    candidates.append(candidate)
    return candidates


def should_try_www(host: str) -> bool:
    labels = [label for label in host.split(".") if label]
    return len(labels) == 2


def canonical_url(value: str | None) -> str | None:
    parsed = urllib.parse.urlparse(value or "")
    if not parsed.scheme or not parsed.netloc:
        return value
    return urllib.parse.urlunparse(parsed._replace(netloc=parsed.netloc.lower()))


def is_bad_host(host: str) -> bool:
    return any(fragment == host or host.endswith("." + fragment) for fragment in BAD_HOST_FRAGMENTS)


def origin_url(value: str | None) -> str | None:
    parsed = urllib.parse.urlparse(value or "")
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    return urllib.parse.urlunparse(parsed._replace(netloc=parsed.netloc.lower(), path="", params="", query="", fragment=""))


def short_error(exc: Exception) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        return f"HTTP {exc.code}"
    reason = getattr(exc, "reason", None)
    if reason:
        return str(reason)[:140]
    return str(exc)[:140]


def _parse_json_response(text: str) -> dict[str, Any]:
    """Parse JSON from the model response, stripping markdown code fences if present."""
    text = text.strip()
    # Strip ```json ... ``` or ``` ... ``` fences
    if text.startswith("```"):
        end = text.rfind("```")
        if end > 3:
            text = text[text.index("\n") + 1:end].strip()
    return json.loads(text)


def extract_with_ollama(company: sqlite3.Row, pages: list[AiPage], model: str, verbose: bool = False) -> tuple[dict[str, Any], dict[str, int]]:
    if not pages:
        raise RuntimeError("No website pages were available for AI extraction")

    payload = {
        "model": model,
        "instructions": (
            "Extract source-backed business data from company-owned website text. "
            "PRIMARY GOAL: Identify the top-level decision maker (owner, CEO, president, or managing director) "
            "and find their direct email address. Search all provided pages — especially contact, team, "
            "leadership, and about pages — for executive names and direct email addresses. "
            "Return only facts explicitly supported by the supplied pages. "
            "Use empty strings for unknown optional values. "
            "Mark recommendation as promote only when confidence is at least 0.85 and the value does not conflict with existing data. "
            "Mark conflicts when page evidence disagrees with existing company data. "
            "Respond with raw JSON only. Do not include markdown, code fences, or any explanation outside the JSON object."
        ),
        "input": json.dumps(
            {
                "company": {
                    "id": company["id"],
                    "name": company["name"],
                    "website": company["website"],
                    "phone": company["phone"],
                    "email": company["email"],
                    "linkedin_url": company["linkedin_url"],
                    "primary_naics": company["primary_naics"],
                    "naics_title": company["naics_title"],
                },
                "pages": [page.__dict__ for page in pages],
            },
            ensure_ascii=False,
        ),
        "text": {
            "format": {
                "type": "json_schema",
                "name": "business_website_extraction",
                "strict": True,
                "schema": EXTRACTION_SCHEMA,
            }
        },
        "max_output_tokens": 1000,
    }
    total_chars = sum(len(p.text) for p in pages)
    if verbose:
        existing = "  |  ".join(filter(None, [
            f"phone: {company['phone']}" if company['phone'] else None,
            f"email: {company['email']}" if company['email'] else None,
        ])) or "no contact data"
        print(f"  ai send : {len(pages)} page(s), {total_chars:,} chars → {model}")
        print(f"            {existing}")
    raw = _call_ollama_api(payload, timeout=90)
    text = response_text(raw)
    if not text:
        raise RuntimeError("Ollama response did not include output text")
    usage = raw.get("usage") or {}
    result = _parse_json_response(text)
    if verbose:
        in_tok = usage.get("prompt_tokens", 0)
        out_tok = usage.get("completion_tokens", 0)
        fields = result.get("company_fields", [])
        execs = result.get("executives", [])
        locs = result.get("locations", [])
        intel = result.get("intel", [])
        print(f"  ai reply: {in_tok}→{out_tok} tokens | {len(fields)} field(s), {len(execs)} exec(s), {len(locs)} location(s), {len(intel)} intel item(s)")
    return result, {
        "input_tokens": int(usage.get("prompt_tokens") or 0),
        "output_tokens": int(usage.get("completion_tokens") or 0),
    }


def make_ssl_context() -> ssl.SSLContext | None:
    try:
        import certifi  # type: ignore
    except ImportError:
        return None
    return ssl.create_default_context(cafile=certifi.where())


def response_text(raw: dict[str, Any]) -> str | None:
    choices = raw.get("choices") or []
    if choices:
        return choices[0].get("message", {}).get("content") or None
    return None


def store_candidates(conn: sqlite3.Connection, run_id: int, company_id: int, extraction: dict[str, Any]) -> int:
    added = 0
    for item in extraction.get("company_fields", []):
        added += add_candidate(
            conn,
            run_id,
            company_id,
            "company_field",
            item.get("field", ""),
            item.get("value", ""),
            item.get("confidence", 0),
            item.get("source_url", ""),
            item.get("evidence", ""),
            item.get("recommendation", "review"),
        )
    for item in extraction.get("locations", []):
        added += add_candidate(conn, run_id, company_id, "location", "address", json.dumps(item), item.get("confidence", 0), item.get("source_url", ""), item.get("evidence", ""), item.get("recommendation", "review"))
    for item in extraction.get("executives", []):
        added += add_candidate(conn, run_id, company_id, "executive", "person", json.dumps(item), item.get("confidence", 0), item.get("source_url", ""), item.get("evidence", ""), item.get("recommendation", "review"))
    for item in extraction.get("intel", []):
        added += add_candidate(conn, run_id, company_id, "intel", item.get("intel_type", "company_page"), json.dumps(item), item.get("confidence", 0), item.get("source_url", ""), item.get("summary", ""), item.get("recommendation", "review"))
    for item in extraction.get("conflicts", []):
        added += add_candidate(conn, run_id, company_id, "conflict", item.get("field", ""), json.dumps(item), 0.0, item.get("source_url", ""), item.get("reason", ""), "review")
    return added


def add_candidate(
    conn: sqlite3.Connection,
    run_id: int,
    company_id: int,
    candidate_type: str,
    field_name: str,
    field_value: str,
    confidence: float,
    source_url: str,
    evidence: str,
    recommendation: str,
) -> int:
    cursor = conn.execute(
        """
        INSERT INTO ai_field_candidates (
            run_id, company_id, candidate_type, field_name, field_value,
            confidence, source_url, evidence, recommendation
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            run_id,
            company_id,
            candidate_type,
            field_name,
            field_value,
            float(confidence or 0),
            empty_to_none(source_url),
            empty_to_none(evidence),
            recommendation if recommendation in {"promote", "review", "ignore"} else "review",
        ),
    )
    return cursor.rowcount


def promote_candidates(conn: sqlite3.Connection, company_id: int, extraction: dict[str, Any]) -> int:
    promoted = 0
    for item in extraction.get("company_fields", []):
        if item.get("recommendation") != "promote" or float(item.get("confidence") or 0) < 0.85:
            continue
        field = item.get("field")
        value = item.get("value")
        if field in {"website", "phone", "email", "linkedin_url", "primary_naics", "naics_title"} and value:
            if field in {"website", "linkedin_url"}:
                value = clean_url(value)
            promoted += int(promote_company_field(conn, company_id, field, value, float(item["confidence"]), "ai_website_extraction", item.get("source_url")))

    for item in extraction.get("locations", []):
        if item.get("recommendation") != "promote" or float(item.get("confidence") or 0) < 0.85:
            continue
        if not (item.get("city") and item.get("state")):
            continue
        conn.execute(
            """
            INSERT INTO locations (
                company_id, street, city, state, postal_code, country,
                confidence, source
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                company_id,
                empty_to_none(item.get("street")),
                empty_to_none(item.get("city")),
                empty_to_none(item.get("state")),
                empty_to_none(item.get("postal_code")),
                empty_to_none(item.get("country")) or "US",
                float(item.get("confidence") or 0.85),
                "ai_website_extraction",
            ),
        )
        promoted += 1

    for item in extraction.get("executives", []):
        if item.get("recommendation") != "promote" or float(item.get("confidence") or 0) < 0.85:
            continue
        first = item.get("first_name")
        last = item.get("last_name")
        if first and last:
            upsert_executive_person(
                conn,
                company_id,
                first,
                last,
                item.get("title"),
                item.get("email"),
                item.get("direct_phone"),
                item.get("linkedin_url"),
                float(item.get("confidence") or 0.85),
                "ai_website_extraction",
                item.get("source_url"),
            )
            promoted += 1

    for item in extraction.get("intel", []):
        if item.get("recommendation") == "ignore":
            continue
        cursor = conn.execute(
            """
            INSERT OR IGNORE INTO company_intel (
                company_id, intel_type, title, summary, url, source, source_url,
                relevance_score, confidence, sales_use
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                company_id,
                item.get("intel_type") or "company_page",
                (item.get("title") or "AI website finding")[:300],
                (item.get("summary") or "")[:1000],
                item.get("source_url"),
                "ai_website_extraction",
                item.get("source_url"),
                float(item.get("relevance_score") or 0),
                float(item.get("confidence") or 0.7),
                item.get("sales_use") or "Review for sales context.",
            ),
        )
        promoted += cursor.rowcount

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
    return promoted


def start_run(conn: sqlite3.Connection, company_id: int, model: str) -> int:
    cursor = conn.execute(
        "INSERT INTO ai_extraction_runs (company_id, model, status) VALUES (?, ?, ?)",
        (company_id, model, "running"),
    )
    conn.commit()
    return int(cursor.lastrowid)


def finish_run(
    conn: sqlite3.Connection,
    run_id: int,
    status: str,
    pages_seen: int,
    candidates_added: int,
    input_tokens: int | None,
    output_tokens: int | None,
    message: str | None,
) -> None:
    conn.execute(
        """
        UPDATE ai_extraction_runs
        SET status = ?, pages_seen = ?, candidates_added = ?,
            input_tokens = ?, output_tokens = ?, message = ?, finished_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """,
        (status, pages_seen, candidates_added, input_tokens, output_tokens, message, run_id),
    )
    conn.commit()
