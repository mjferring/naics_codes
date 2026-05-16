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
    spider_parser.add_argument("--limit", type=int, default=25)
    spider_parser.add_argument("--max-pages", type=int, default=8)

    edgar_parser = sub.add_parser("enrich-edgar")
    edgar_parser.add_argument("--naics")
    edgar_parser.add_argument("--state")
    edgar_parser.add_argument("--limit", type=int, default=200)

    ai_parser = sub.add_parser("ai-extract")
    ai_parser.add_argument("--naics")
    ai_parser.add_argument("--state")
    ai_parser.add_argument("--limit", type=int, default=10)
    ai_parser.add_argument("--max-pages", type=int, default=5)
    ai_parser.add_argument("--model", default=DEFAULT_MODEL)
    ai_parser.add_argument("--verbose", action="store_true", help="Print website crawl failures while extracting.")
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
            company_ids = select_company_ids(conn, args.naics, args.state, args.limit)
            pages_seen, findings_added = spider_companies(conn, company_ids, args.max_pages)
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
            company_ids = select_company_ids(conn, args.naics, args.state, args.limit)
            try:
                checked, pages_seen, candidates_added = ai_extract_companies(
                    conn,
                    company_ids,
                    model=args.model,
                    max_pages=args.max_pages,
                    promote=args.promote,
                    verbose=args.verbose,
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


def select_company_ids(conn, naics: str | None, state: str | None, limit: int) -> list[int]:
    where = ["website IS NOT NULL"]
    params: list[str] = []
    if naics:
        where.append("primary_naics LIKE ?")
        params.append(f"{naics}%")
    if state:
        where.append("state = ?")
        params.append(state.upper())
    rows = conn.execute(
        f"SELECT id FROM company_search WHERE {' AND '.join(where)} ORDER BY quality_score ASC LIMIT ?",
        (*params, limit),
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
