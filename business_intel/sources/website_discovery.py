from __future__ import annotations

import http.client
import json
import os
import re
import sqlite3
import ssl
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from html import unescape
from typing import Any, Callable

from business_intel.db import clean_url, empty_to_none, promote_company_field
from business_intel.sources.ai_extract import OPENAI_URL, openai_ssl_context
from business_intel.sources.spider import fetch_page

SEARCH_URL = "https://html.duckduckgo.com/html/"
DEFAULT_DISCOVERY_MODEL = os.environ.get("BUSINESS_INTEL_DISCOVERY_MODEL", "gpt-5.4-mini")
FETCH_ERRORS = (
    urllib.error.URLError,
    TimeoutError,
    ValueError,
    UnicodeDecodeError,
    OSError,
    http.client.HTTPException,
)

LEGAL_TERMS = {
    "inc", "llc", "ltd", "co", "corp", "corporation", "company", "incorporated",
    "limited", "lp", "llp", "plc", "group", "holdings", "enterprises", "services",
    "service", "systems", "international",
}
GENERIC_TERMS = {
    "the", "and", "of", "for", "in", "ia", "iowa", "des", "moines",
    "urbandale", "grimes", "waukee", "council", "bluffs", "cedar", "rapids",
}
BAD_HOST_FRAGMENTS = {
    "facebook.com", "linkedin.com", "instagram.com", "twitter.com", "x.com",
    "youtube.com", "yelp.com", "bbb.org", "chamberofcommerce.com", "mapquest.com",
    "dnb.com", "zoominfo.com", "apollo.io", "buzzfile.com", "opencorporates.com",
}


@dataclass
class WebsiteCandidate:
    url: str
    source: str
    confidence: float
    evidence: str
    title: str = ""
    text_sample: str = ""


def discover_websites(
    conn: sqlite3.Connection,
    company_ids: list[int],
    *,
    search_web: bool = True,
    use_ai: bool = False,
    promote: bool = False,
    allow_insecure_tls: bool = False,
    verbose: bool = False,
    model: str = DEFAULT_DISCOVERY_MODEL,
    search_first_ai: bool = True,
    progress: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[int, int, int]:
    checked = 0
    stored = 0
    promoted = 0
    total = len(company_ids)
    for index, company_id in enumerate(company_ids, start=1):
        company = conn.execute("SELECT * FROM company_search WHERE id = ?", (company_id,)).fetchone()
        if not company:
            if progress:
                progress({"current": index, "total": total, "company_id": company_id, "status": "skipped"})
            continue
        checked += 1
        run_id = start_run(conn, company_id, model if use_ai else "website-discovery")
        try:
            if use_ai and search_web and search_first_ai:
                candidates, usage = search_websites_with_ai(company, model)
            else:
                usage = {}
                candidates = find_candidates(company, search_web, allow_insecure_tls, verbose)
            if use_ai and candidates and not search_first_ai:
                candidates = rank_with_ai(company, candidates, model)
            best = candidates[0] if candidates else None
            for candidate in candidates[:5]:
                stored += store_candidate(conn, run_id, company_id, candidate)
            if promote and best and best.confidence >= 0.82:
                promoted += int(
                    promote_company_field(
                        conn,
                        company_id,
                        "website",
                        best.url,
                        min(best.confidence, 0.95),
                        "website_discovery",
                        best.url,
                    )
                )
            finish_run(
                conn,
                run_id,
                "completed",
                0,
                min(len(candidates), 5),
                usage.get("input_tokens"),
                usage.get("output_tokens"),
                f"Best candidate: {best.url} ({best.confidence:.2f})" if best else "No website candidate found",
            )
            if verbose:
                if best:
                    print(f"{company_id} {company['name']}: {best.url} confidence {best.confidence:.2f}")
                else:
                    print(f"{company_id} {company['name']}: no website candidate found")
            if progress:
                progress(
                    {
                        "current": index,
                        "total": total,
                        "company_id": company_id,
                        "company_name": company["name"],
                        "status": "completed",
                        "candidates_added": stored,
                        "promoted": promoted,
                        "message": f"Best candidate: {best.url} ({best.confidence:.2f})" if best else "No website candidate found",
                    }
                )
        except Exception as exc:
            finish_run(conn, run_id, "failed", 0, 0, None, None, str(exc)[:500])
            if verbose:
                print(f"{company_id} {company['name']}: discovery failed: {exc}")
            if progress:
                progress(
                    {
                        "current": index,
                        "total": total,
                        "company_id": company_id,
                        "company_name": company["name"],
                        "status": "failed",
                        "candidates_added": stored,
                        "promoted": promoted,
                        "message": str(exc)[:200],
                    }
                )
    conn.commit()
    return checked, stored, promoted


def search_websites_with_ai(company: sqlite3.Row, model: str) -> tuple[list[WebsiteCandidate], dict[str, int]]:
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY is required when --use-ai is set")
    payload = {
        "model": model,
        "tools": [{"type": "web_search"}],
        "tool_choice": "auto",
        "instructions": (
            "Use web search to find the official company-owned website for the provided business. "
            "Search using the company name, city, and state. Prefer the company's own domain over directories, "
            "social media, distributor listings, maps, review sites, data brokers, or job boards. "
            "Return JSON only. Do not wrap it in markdown."
        ),
        "input": (
            "Find the most likely official website for this company.\n"
            f"Company name: {company['name']}\n"
            f"City: {company['city'] or ''}\n"
            f"State: {company['state'] or ''}\n"
            f"Existing website in database: {company['website'] or ''}\n\n"
            "Return this exact JSON shape:\n"
            "{\n"
            '  "candidates": [\n'
            '    {"url": "https://example.com", "title": "result title", "snippet": "why this appears relevant", '
            '"confidence": 0.0, "reason": "short evidence-based reason", "is_official": true}\n'
            "  ],\n"
            '  "best_url": "https://example.com",\n'
            '  "replace_existing": true,\n'
            '  "notes": "short explanation"\n'
            "}\n"
            "Confidence should be 0 to 1. Include at most 5 candidates."
        ),
        "max_output_tokens": 1800,
    }
    request = urllib.request.Request(
        OPENAI_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=90, context=openai_ssl_context()) as response:
            raw = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"OpenAI API request failed: {exc.code} {detail[:500]}") from exc
    text = response_text(raw)
    if not text:
        return [], token_usage(raw)
    data = parse_json_text(text)
    candidates = []
    best_url = candidate_origin(data.get("best_url"))
    for item in data.get("candidates", []):
        url = candidate_origin(item.get("url"))
        if not url or is_bad_host(urllib.parse.urlparse(url).netloc.lower().removeprefix("www.")):
            continue
        confidence = max(0.0, min(float(item.get("confidence") or 0), 1.0))
        if best_url and url == best_url:
            confidence = max(confidence, 0.86)
        candidates.append(
            WebsiteCandidate(
                url=url,
                source="openai_web_search",
                confidence=round(confidence, 3),
                evidence=f"{item.get('title', '')} | {item.get('snippet', '')} | AI: {item.get('reason', '')}",
                title=str(item.get("title") or ""),
                text_sample=str(item.get("snippet") or ""),
            )
        )
    return sorted(dedupe_candidates(candidates), key=lambda item: item.confidence, reverse=True), token_usage(raw)


def parse_json_text(text: str) -> dict[str, Any]:
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:json)?\s*", "", stripped)
        stripped = re.sub(r"\s*```$", "", stripped)
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        start = stripped.find("{")
        end = stripped.rfind("}")
        if start >= 0 and end > start:
            return json.loads(stripped[start : end + 1])
        raise


def token_usage(raw: dict[str, Any]) -> dict[str, int]:
    usage = raw.get("usage") or {}
    return {
        "input_tokens": int(usage.get("input_tokens") or 0),
        "output_tokens": int(usage.get("output_tokens") or 0),
    }


def dedupe_candidates(candidates: list[WebsiteCandidate]) -> list[WebsiteCandidate]:
    by_host: dict[str, WebsiteCandidate] = {}
    for candidate in candidates:
        host = urllib.parse.urlparse(candidate.url).netloc.lower().removeprefix("www.")
        current = by_host.get(host)
        if not current or candidate.confidence > current.confidence:
            by_host[host] = candidate
    return list(by_host.values())


def find_candidates(company: sqlite3.Row, search_web: bool, allow_insecure_tls: bool, verbose: bool) -> list[WebsiteCandidate]:
    raw_urls = []
    if company["website"]:
        raw_urls.append(str(company["website"]))
    raw_urls.extend(heuristic_domains(company["name"]))
    if search_web:
        raw_urls.extend(search_result_urls(search_query(company), allow_insecure_tls))

    seen_hosts: set[str] = set()
    candidates: list[WebsiteCandidate] = []
    for raw_url in raw_urls:
        url = candidate_origin(raw_url)
        if not url:
            continue
        host = urllib.parse.urlparse(url).netloc.lower().removeprefix("www.")
        if host in seen_hosts or is_bad_host(host):
            continue
        seen_hosts.add(host)
        candidate = verify_candidate(company, url, allow_insecure_tls)
        if candidate:
            candidates.append(candidate)
        elif verbose:
            print(f"{company['id']} {company['name']}: rejected {url}")
    return sorted(candidates, key=lambda item: item.confidence, reverse=True)


def heuristic_domains(name: str) -> list[str]:
    tokens = name_tokens(name)
    if not tokens:
        return []
    joined = "".join(tokens)
    dashed = "-".join(tokens)
    compact = "".join(token[:1] for token in tokens) + "".join(tokens[1:])
    roots = [joined, dashed]
    if len(tokens) > 1:
        roots.append(compact)
    urls = []
    for root in dict.fromkeys(roots):
        for tld in ("com", "net", "us"):
            urls.append(f"https://{root}.{tld}")
    return urls


def name_tokens(name: str) -> list[str]:
    base = re.sub(r"\s+-\s+.*$", "", name.lower())
    words = re.findall(r"[a-z0-9]+", base)
    return [word for word in words if word not in LEGAL_TERMS and word not in GENERIC_TERMS and len(word) > 1]


def search_query(company: sqlite3.Row) -> str:
    parts = [company["name"]]
    if company["city"]:
        parts.append(company["city"])
    if company["state"]:
        parts.append(company["state"])
    parts.append("official website")
    return " ".join(str(part) for part in parts if part)


def search_result_urls(query: str, allow_insecure_tls: bool) -> list[str]:
    body = fetch_search(query, allow_insecure_tls)
    urls: list[str] = []
    for href in re.findall(r'(?is)<a[^>]+class="result__a"[^>]+href="([^"]+)"', body):
        decoded = unescape(href)
        parsed = urllib.parse.urlparse(decoded)
        if parsed.netloc.endswith("duckduckgo.com"):
            params = urllib.parse.parse_qs(parsed.query)
            decoded = params.get("uddg", [decoded])[0]
        urls.append(decoded)
    return urls


def fetch_search(query: str, allow_insecure_tls: bool) -> str:
    data = urllib.parse.urlencode({"q": query}).encode("utf-8")
    request = urllib.request.Request(
        SEARCH_URL,
        data=data,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; BusinessIntelBuilder/0.1; +local research tool)",
            "Content-Type": "application/x-www-form-urlencoded",
        },
        method="POST",
    )
    context = ssl._create_unverified_context() if allow_insecure_tls else openai_ssl_context()
    with urllib.request.urlopen(request, timeout=20, context=context) as response:
        return response.read(1_000_000).decode("utf-8", errors="replace")


def verify_candidate(company: sqlite3.Row, url: str, allow_insecure_tls: bool) -> WebsiteCandidate | None:
    for candidate in scheme_and_host_candidates(url):
        try:
            page = fetch_page(candidate, verify_tls=not allow_insecure_tls)
        except FETCH_ERRORS:
            continue
        host = urllib.parse.urlparse(page.url).netloc.lower().removeprefix("www.")
        if is_bad_host(host):
            continue
        confidence = score_page(company, page.url, page.title, page.text)
        if confidence < 0.35:
            continue
        return WebsiteCandidate(
            url=candidate_origin(page.url) or candidate,
            source="website_discovery",
            confidence=confidence,
            evidence=f"{page.title} | {page.text[:260]}",
            title=page.title,
            text_sample=page.text[:1200],
        )
    return None


def score_page(company: sqlite3.Row, url: str, title: str, text: str) -> float:
    tokens = name_tokens(company["name"])
    haystack = f"{url} {title} {text[:3000]}".lower()
    score = 0.15
    if tokens:
        matched = sum(1 for token in tokens if token in haystack)
        score += min(matched / len(tokens), 1.0) * 0.55
    if company["city"] and str(company["city"]).lower() in haystack:
        score += 0.1
    if company["state"] and str(company["state"]).lower() in haystack:
        score += 0.05
    if any(term in haystack for term in ("official", "contact", "about", "locations")):
        score += 0.05
    return round(min(score, 0.95), 3)


def rank_with_ai(company: sqlite3.Row, candidates: list[WebsiteCandidate], model: str) -> list[WebsiteCandidate]:
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY is required when --use-ai is set")
    payload = {
        "model": model,
        "instructions": (
            "Choose the most likely official website for the company. Prefer company-owned sites over directories, "
            "social media, marketplaces, or unrelated businesses. Return JSON with candidate indexes and confidence."
        ),
        "input": json.dumps(
            {
                "company": {
                    "name": company["name"],
                    "city": company["city"],
                    "state": company["state"],
                    "existing_website": company["website"],
                },
                "candidates": [
                    {
                        "index": index,
                        "url": candidate.url,
                        "title": candidate.title,
                        "text_sample": candidate.text_sample[:900],
                        "heuristic_confidence": candidate.confidence,
                    }
                    for index, candidate in enumerate(candidates[:8])
                ],
            }
        ),
        "text": {
            "format": {
                "type": "json_schema",
                "name": "website_discovery_ranking",
                "strict": True,
                "schema": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["rankings"],
                    "properties": {
                        "rankings": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "additionalProperties": False,
                                "required": ["index", "confidence", "reason"],
                                "properties": {
                                    "index": {"type": "integer"},
                                    "confidence": {"type": "number"},
                                    "reason": {"type": "string"},
                                },
                            },
                        }
                    },
                },
            }
        },
        "max_output_tokens": 1200,
    }
    request = urllib.request.Request(
        OPENAI_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=60, context=openai_ssl_context()) as response:
            raw = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"OpenAI API request failed: {exc.code} {detail[:300]}") from exc
    text = response_text(raw)
    if not text:
        return candidates
    ranking = json.loads(text)
    by_index = {item["index"]: item for item in ranking.get("rankings", [])}
    adjusted = []
    for index, candidate in enumerate(candidates):
        ai = by_index.get(index)
        if ai:
            candidate.confidence = round((candidate.confidence + float(ai["confidence"])) / 2, 3)
            candidate.evidence = f"{candidate.evidence} | AI: {ai.get('reason', '')}"
        adjusted.append(candidate)
    return sorted(adjusted, key=lambda item: item.confidence, reverse=True)


def response_text(raw: dict[str, Any]) -> str | None:
    if raw.get("output_text"):
        return raw["output_text"]
    for item in raw.get("output", []):
        for content in item.get("content", []):
            if content.get("type") in ("output_text", "text") and content.get("text"):
                return content["text"]
    return None


def store_candidate(conn: sqlite3.Connection, run_id: int, company_id: int, candidate: WebsiteCandidate) -> int:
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
            "website_discovery",
            "website",
            candidate.url,
            candidate.confidence,
            candidate.url,
            candidate.evidence[:1000],
            "promote" if candidate.confidence >= 0.82 else "review",
        ),
    )
    return cursor.rowcount


def candidate_origin(value: str | None) -> str | None:
    url = clean_url(value)
    if not url:
        return None
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    if is_bad_host(parsed.netloc.lower().removeprefix("www.")):
        return None
    return urllib.parse.urlunparse(parsed._replace(netloc=parsed.netloc.lower(), path="", params="", query="", fragment="")).rstrip("/")


def scheme_and_host_candidates(url: str) -> list[str]:
    parsed = urllib.parse.urlparse(url)
    host = parsed.netloc.lower()
    host_variants = [host]
    if host.startswith("www."):
        host_variants.append(host[4:])
    elif len([part for part in host.split(".") if part]) == 2:
        host_variants.append(f"www.{host}")
    candidates = []
    for scheme in ("https", "http"):
        for host_variant in host_variants:
            candidate = urllib.parse.urlunparse(parsed._replace(scheme=scheme, netloc=host_variant, path="", params="", query="", fragment="")).rstrip("/")
            if candidate not in candidates:
                candidates.append(candidate)
    return candidates


def is_bad_host(host: str) -> bool:
    return any(fragment == host or host.endswith("." + fragment) for fragment in BAD_HOST_FRAGMENTS)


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
