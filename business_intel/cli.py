from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

from business_intel.db import connect, init_db, rows_to_dicts
from business_intel.quality import rescore_all
from business_intel.server import serve
from business_intel.sources.ai_extract import DEFAULT_MODEL, ai_extract_companies
from business_intel.sources.csv_import import import_csv
from business_intel.sources.sec_edgar import enrich_from_edgar, load_company_tickers
from business_intel.sources.spider import spider_companies
from business_intel.sources.website import enrich_from_websites
from business_intel.sources.website_discovery import DEFAULT_DISCOVERY_MODEL, discover_websites


def main() -> None:
    parser = argparse.ArgumentParser(description="Build and browse NAICS-targeted business intelligence.")
    parser.add_argument("--db", default="data/business_intel.sqlite3")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init")

    import_parser = sub.add_parser("import-csv")
    import_parser.add_argument("path")

    enrich_parser = sub.add_parser("enrich")
    enrich_parser.add_argument("--naics")
    enrich_parser.add_argument("--state")
    enrich_parser.add_argument("--limit", type=int, default=100)

    spider_parser = sub.add_parser("spider")
    spider_parser.add_argument("--naics")
    spider_parser.add_argument("--state")
    spider_parser.add_argument("--limit", type=int, default=None, help="Max companies to process (default: all).")
    spider_parser.add_argument("--max-pages", type=int, default=8)
    spider_parser.add_argument("--verbose", action="store_true", default=True, help="Print per-company and per-page progress (default: on).")
    spider_parser.add_argument("--quiet", action="store_true", help="Suppress verbose output.")

    edgar_parser = sub.add_parser("enrich-edgar")
    edgar_parser.add_argument("--naics")
    edgar_parser.add_argument("--state")
    edgar_parser.add_argument("--limit", type=int, default=200)

    ai_parser = sub.add_parser("ai-extract")
    ai_parser.add_argument("--naics")
    ai_parser.add_argument("--state")
    ai_parser.add_argument("--limit", type=int, default=None, help="Max companies to process (default: all).")
    ai_parser.add_argument("--max-pages", type=int, default=5)
    ai_parser.add_argument("--model", default=DEFAULT_MODEL)
    ai_parser.add_argument("--verbose", action="store_true", default=True, help="Print per-company progress (default: on).")
    ai_parser.add_argument("--quiet", action="store_true", help="Suppress verbose output.")
    ai_parser.add_argument(
        "--allow-insecure-tls",
        action="store_true",
        help="Fetch website pages even when a site has a broken TLS certificate chain.",
    )
    ai_parser.add_argument(
        "--promote",
        action="store_true",
        help="Promote high-confidence non-conflicting AI candidates into official records.",
    )

    discover_parser = sub.add_parser("website-discover")
    discover_parser.add_argument("--naics")
    discover_parser.add_argument("--state")
    discover_parser.add_argument("--limit", type=int)
    discover_parser.add_argument("--include-existing", action="store_true", help="Also check companies that already have a website.")
    discover_parser.add_argument("--no-search-web", action="store_true", help="Use name-derived domain guesses only; do not query web search.")
    discover_parser.add_argument(
        "--use-ai",
        action="store_true",
        help="Use OpenAI web search to find and rank official website candidates.",
    )
    discover_parser.add_argument(
        "--local-search-first",
        action="store_true",
        help="Use local search/heuristics first, then AI ranking. Default with --use-ai is OpenAI web search first.",
    )
    discover_parser.add_argument("--model", default=DEFAULT_DISCOVERY_MODEL)
    discover_parser.add_argument("--verbose", action="store_true", default=True, help="Print per-company progress (default: on).")
    discover_parser.add_argument("--quiet", action="store_true", help="Suppress verbose output.")
    discover_parser.add_argument("--allow-insecure-tls", action="store_true")
    discover_parser.add_argument("--promote", action="store_true", help="Promote high-confidence website candidates.")

    sub.add_parser("score")

    serve_parser = sub.add_parser("serve")
    serve_parser.add_argument("--host", default="127.0.0.1")
    serve_parser.add_argument("--port", type=int, default=8765)

    export_parser = sub.add_parser("export-csv")
    export_parser.add_argument("path")

    args = parser.parse_args()

    if args.command == "serve":
        serve(args.host, args.port)
        return

    with connect(args.db) as conn:
        init_db(conn)

        if args.command == "init":
            print(f"Initialized {args.db}")
        elif args.command == "import-csv":
            count = import_csv(conn, args.path)
            print(f"Imported {count} companies from {args.path}")
        elif args.command == "enrich":
            company_ids = select_company_ids(conn, args.naics, args.state, args.limit)
            seen, changed = enrich_from_websites(conn, company_ids)
            rescored = rescore_all(conn)
            conn.execute(
                """
                INSERT INTO enrichment_jobs (
                    connector, status, filters_json, finished_at, records_seen, records_changed, message
                )
                VALUES (?, ?, ?, CURRENT_TIMESTAMP, ?, ?, ?)
                """,
                (
                    "website_scrape",
                    "completed",
                    json.dumps({"naics": args.naics, "state": args.state, "limit": args.limit}),
                    seen,
                    changed,
                    f"Rescored {rescored} companies",
                ),
            )
            conn.commit()
            print(f"Enrichment completed: saw {seen}, changed {changed}, rescored {rescored}")
        elif args.command == "spider":
            company_ids = select_company_ids(conn, args.naics, args.state, args.limit, run_table="spider_runs")
            pages_seen, findings_added = spider_companies(conn, company_ids, args.max_pages, verbose=args.verbose and not args.quiet)
            conn.execute(
                """
                INSERT INTO enrichment_jobs (
                    connector, status, filters_json, finished_at, records_seen, records_changed, message
                )
                VALUES (?, ?, ?, CURRENT_TIMESTAMP, ?, ?, ?)
                """,
                (
                    "company_spider",
                    "completed",
                    json.dumps(
                        {
                            "naics": args.naics,
                            "state": args.state,
                            "limit": args.limit,
                            "max_pages": args.max_pages,
                        }
                    ),
                    pages_seen,
                    findings_added,
                    f"Spidered {len(company_ids)} companies",
                ),
            )
            conn.commit()
            print(f"Spider completed: visited {pages_seen} pages, added {findings_added} findings")
        elif args.command == "enrich-edgar":
            company_ids = select_company_ids_any(conn, args.naics, args.state, args.limit)
            print(f"Fetching SEC EDGAR tickers list...")
            try:
                tickers = load_company_tickers()
            except Exception as exc:
                print(f"Failed to load EDGAR tickers: {exc}")
                return
            seen, added = enrich_from_edgar(conn, company_ids, tickers)
            print(f"EDGAR enrichment completed: checked {seen} companies, added {added} intel items")
        elif args.command == "ai-extract":
            company_ids = select_company_ids(conn, args.naics, args.state, args.limit, run_table="ai_extraction_runs")
            try:
                checked, pages_seen, candidates_added = ai_extract_companies(
                    conn,
                    company_ids,
                    model=args.model,
                    max_pages=args.max_pages,
                    promote=args.promote,
                    verbose=args.verbose and not args.quiet,
                    allow_insecure_tls=args.allow_insecure_tls,
                )
            except RuntimeError as exc:
                print(f"AI extraction failed: {exc}")
                return
            conn.execute(
                """
                INSERT INTO enrichment_jobs (
                    connector, status, filters_json, finished_at, records_seen, records_changed, message
                )
                VALUES (?, ?, ?, CURRENT_TIMESTAMP, ?, ?, ?)
                """,
                (
                    "ai_website_extraction",
                    "completed",
                    json.dumps(
                        {
                            "naics": args.naics,
                            "state": args.state,
                            "limit": args.limit,
                            "max_pages": args.max_pages,
                            "model": args.model,
                            "promote": args.promote,
                            "allow_insecure_tls": args.allow_insecure_tls,
                        }
                    ),
                    pages_seen,
                    candidates_added,
                    f"AI extraction checked {checked} companies",
                ),
            )
            conn.commit()
            print(
                "AI extraction completed: "
                f"checked {checked} companies, read {pages_seen} pages, "
                f"stored {candidates_added} candidates"
            )
        elif args.command == "website-discover":
            company_ids = select_company_ids_for_discovery(
                conn,
                args.naics,
                args.state,
                args.limit,
                args.include_existing,
            )
            try:
                checked, stored, promoted = discover_websites(
                    conn,
                    company_ids,
                    search_web=not args.no_search_web,
                    use_ai=args.use_ai,
                    promote=args.promote,
                    allow_insecure_tls=args.allow_insecure_tls,
                    verbose=args.verbose and not args.quiet,
                    model=args.model,
                    search_first_ai=not args.local_search_first,
                )
            except RuntimeError as exc:
                print(f"Website discovery failed: {exc}")
                return
            conn.execute(
                """
                INSERT INTO enrichment_jobs (
                    connector, status, filters_json, finished_at, records_seen, records_changed, message
                )
                VALUES (?, ?, ?, CURRENT_TIMESTAMP, ?, ?, ?)
                """,
                (
                    "website_discovery",
                    "completed",
                    json.dumps(
                        {
                            "naics": args.naics,
                            "state": args.state,
                            "limit": args.limit,
                            "include_existing": args.include_existing,
                            "search_web": not args.no_search_web,
                            "use_ai": args.use_ai,
                            "search_first_ai": not args.local_search_first,
                            "model": args.model,
                            "promote": args.promote,
                            "allow_insecure_tls": args.allow_insecure_tls,
                        }
                    ),
                    checked,
                    stored,
                    f"Promoted {promoted} website candidates",
                ),
            )
            conn.commit()
            print(
                "Website discovery completed: "
                f"checked {checked} companies, stored {stored} candidates, promoted {promoted}"
            )
        elif args.command == "score":
            count = rescore_all(conn)
            print(f"Rescored {count} companies")
        elif args.command == "export-csv":
            export_csv(conn, args.path)
            print(f"Exported companies to {args.path}")


def select_company_ids_any(conn, naics: str | None, state: str | None, limit: int) -> list[int]:
    """Select company IDs without requiring a website (used for EDGAR lookup)."""
    where: list[str] = []
    params: list[str] = []
    if naics:
        where.append("primary_naics LIKE ?")
        params.append(f"{naics}%")
    if state:
        where.append("state = ?")
        params.append(state.upper())
    where_sql = "WHERE " + " AND ".join(where) if where else ""
    rows = conn.execute(
        f"SELECT id FROM company_search {where_sql} ORDER BY quality_score DESC LIMIT ?",
        (*params, limit),
    ).fetchall()
    return [int(row["id"]) for row in rows]


def select_company_ids(
    conn,
    naics: str | None,
    state: str | None,
    limit: int | None,
    run_table: str | None = None,
) -> list[int]:
    """Select company IDs with a website.

    When *run_table* is given (e.g. ``'spider_runs'`` or ``'ai_extraction_runs'``),
    companies are ordered by their most recent completed run — oldest (or never-run)
    first — so each successive invocation advances to a fresh batch.
    When *limit* is None, all matching companies are selected.
    """
    where = ["cs.website IS NOT NULL"]
    params: list = []
    if naics:
        where.append("cs.primary_naics LIKE ?")
        params.append(f"{naics}%")
    if state:
        where.append("cs.state = ?")
        params.append(state.upper())

    where_sql = "WHERE " + " AND ".join(where)
    limit_sql = "LIMIT ?" if limit is not None else ""

    if run_table:
        sql = (
            f"SELECT cs.id, MAX(r.finished_at) AS last_run"
            f" FROM company_search cs"
            f" LEFT JOIN {run_table} r ON r.company_id = cs.id AND r.status = 'completed'"
            f" {where_sql}"
            f" GROUP BY cs.id"
            f" ORDER BY last_run ASC, cs.quality_score ASC"
            f" {limit_sql}"
        )
    else:
        sql = (
            f"SELECT cs.id"
            f" FROM company_search cs"
            f" {where_sql}"
            f" ORDER BY cs.quality_score ASC"
            f" {limit_sql}"
        )

    if limit is not None:
        params.append(limit)
    rows = conn.execute(sql, params).fetchall()
    return [int(row["id"]) for row in rows]


def select_company_ids_for_discovery(
    conn,
    naics: str | None,
    state: str | None,
    limit: int | None,
    include_existing: bool,
) -> list[int]:
    where: list[str] = []
    params: list[str] = []
    if not include_existing:
        where.append("website IS NULL")
    if naics:
        where.append("primary_naics LIKE ?")
        params.append(f"{naics}%")
    if state:
        where.append("state = ?")
        params.append(state.upper())
    where_sql = "WHERE " + " AND ".join(where) if where else ""
    limit_sql = "LIMIT ?" if limit else ""
    if limit:
        params.append(str(limit))
    rows = conn.execute(
        f"SELECT id FROM company_search {where_sql} ORDER BY quality_score ASC, name COLLATE NOCASE {limit_sql}",
        params,
    ).fetchall()
    return [int(row["id"]) for row in rows]


def export_csv(conn, path: str) -> None:
    rows = rows_to_dicts(conn.execute("SELECT * FROM company_search ORDER BY quality_score DESC").fetchall())
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with Path(path).open("w", newline="", encoding="utf-8") as handle:
        if not rows:
            handle.write("")
            return
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    main()
