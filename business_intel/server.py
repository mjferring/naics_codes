from __future__ import annotations

import json
import mimetypes
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from business_intel import api
from business_intel.db import connect, init_db
from business_intel.sources.csv_import import import_csv_text
from business_intel.sources.sec_edgar import enrich_from_edgar, load_company_tickers
from business_intel.sources.spider import spider_companies

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "web"


class Handler(BaseHTTPRequestHandler):
    db_path = ROOT / "data" / "business_intel.sqlite3"

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/api/companies":
            try:
                with connect(self.db_path) as conn:
                    self.json(api.list_companies(conn, parsed.query))
            except ValueError as exc:
                self.json({"error": "invalid_query", "message": str(exc)}, 400)
            return
        if parsed.path.startswith("/api/companies/"):
            try:
                company_id = int(parsed.path.rsplit("/", 1)[-1])
            except ValueError:
                self.json({"error": "invalid_company_id", "message": "Company id must be an integer."}, 400)
                return
            with connect(self.db_path) as conn:
                detail = api.company_detail(conn, company_id)
                self.json(detail, 404 if detail.get("error") == "not_found" else 200)
            return
        if parsed.path == "/api/stats":
            with connect(self.db_path) as conn:
                self.json(api.stats(conn))
            return
        if parsed.path.startswith("/company/"):
            self.static("/company.html")
            return
        self.static(parsed.path)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/api/import-csv":
            self.import_csv()
            return
        if parsed.path == "/api/spider":
            self.run_spider()
            return
        if parsed.path == "/api/edgar":
            self.run_edgar()
            return
        self.send_error(404)

    def do_PATCH(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path.startswith("/api/companies/"):
            try:
                company_id = int(parsed.path.rsplit("/", 1)[-1])
            except ValueError:
                self.send_error(400)
                return
            self.update_field(company_id)
            return
        if parsed.path.startswith("/api/executives/"):
            try:
                executive_id = int(parsed.path.rsplit("/", 1)[-1])
            except ValueError:
                self.send_error(400)
                return
            self.update_executive(executive_id)
            return
        self.send_error(404)

    def import_csv(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            self.json({"error": "empty_request"}, 400)
            return
        if length > 20_000_000:
            self.json({"error": "file_too_large", "message": "CSV uploads are limited to 20 MB."}, 413)
            return
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            csv_text = payload.get("csv", "")
            source = payload.get("source") or payload.get("filename") or "browser_upload"
            with connect(self.db_path) as conn:
                init_db(conn)
                count = import_csv_text(conn, csv_text, source)
        except (json.JSONDecodeError, UnicodeDecodeError):
            self.json({"error": "invalid_json", "message": "Upload request was not valid JSON."}, 400)
            return
        except ValueError as exc:
            self.json({"error": "invalid_csv", "message": str(exc)}, 400)
            return
        self.json({"imported": count, "source": source})

    def run_spider(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            naics = clean_filter(payload.get("naics"))
            state = clean_filter(payload.get("state"))
            raw_limit = payload.get("limit")
            limit = int(raw_limit) if raw_limit not in (None, "", 0) else None
            if limit is not None and limit <= 0:
                limit = None
            offset = max(int(payload.get("offset") or 0), 0)
            max_pages = max(int(payload.get("max_pages") or 5), 1)
            with connect(self.db_path) as conn:
                init_db(conn)
                company_ids = select_company_ids(conn, naics, state, limit, offset)
                pages_seen, findings_added = spider_companies(conn, company_ids, max_pages)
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
                        json.dumps({"naics": naics, "state": state, "limit": limit, "max_pages": max_pages}),
                        pages_seen,
                        findings_added,
                        f"Spidered {len(company_ids)} companies from browser",
                    ),
                )
                conn.commit()
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
            self.json({"error": "invalid_spider_request", "message": str(exc)}, 400)
            return
        self.json(
            {
                "companies": len(company_ids),
                "pages_seen": pages_seen,
                "findings_added": findings_added,
                "limit": limit,
                "offset": offset,
                "next_offset": offset + len(company_ids),
                "has_more": len(company_ids) == limit,
                "max_pages": max_pages,
            }
        )

    def run_edgar(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            naics = clean_filter(payload.get("naics"))
            state = clean_filter(payload.get("state"))
            limit = min(max(int(payload.get("limit") or 100), 1), 2000)
            with connect(self.db_path) as conn:
                init_db(conn)
                company_ids = select_company_ids_any(conn, naics, state, limit)
                tickers = load_company_tickers()
                seen, added = enrich_from_edgar(conn, company_ids, tickers)
                conn.execute(
                    """
                    INSERT INTO enrichment_jobs (
                        connector, status, filters_json, finished_at, records_seen, records_changed, message
                    )
                    VALUES (?, ?, ?, CURRENT_TIMESTAMP, ?, ?, ?)
                    """,
                    (
                        "sec_edgar",
                        "completed",
                        json.dumps({"naics": naics, "state": state, "limit": limit}),
                        seen,
                        added,
                        f"Searched EDGAR for {seen} companies, added {added} filings",
                    ),
                )
                conn.commit()
        except Exception as exc:
            self.json({"error": "edgar_failed", "message": str(exc)}, 500)
            return
        self.json({"companies_checked": seen, "intel_added": added})

    def update_field(self, company_id: int) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            table = str(payload.get("table") or "company")
            field = str(payload.get("field") or "")
            value = payload.get("value")
            with connect(self.db_path) as conn:
                init_db(conn)
                result = api.update_company_field(conn, company_id, table, field, value)
        except (json.JSONDecodeError, ValueError) as exc:
            self.json({"error": "invalid_request", "message": str(exc)}, 400)
            return
        self.json(result, 400 if "error" in result else 200)

    def update_executive(self, executive_id: int) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            field = str(payload.get("field") or "")
            value = payload.get("value")
            with connect(self.db_path) as conn:
                result = api.update_executive_field(conn, executive_id, field, value)
        except (json.JSONDecodeError, ValueError) as exc:
            self.json({"error": "invalid_request", "message": str(exc)}, 400)
            return
        self.json(result, 400 if "error" in result else 200)

    def json(self, payload: dict, status: int = 200) -> None:
        body = api.dumps(payload)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def static(self, path: str) -> None:
        target = static_target(path)
        if target is None or not target.exists() or not target.is_file():
            self.send_error(404)
            return
        body = target.read_bytes()
        content_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return


def serve(host: str = "127.0.0.1", port: int = 8765) -> None:
    with connect(Handler.db_path) as conn:
        init_db(conn)
    try:
        server = ThreadingHTTPServer((host, port), Handler)
    except OSError as exc:
        if exc.errno == 48:
            print(
                f"Port {port} is already in use on {host}. "
                f"Stop the existing server or run with --port {port + 1}.",
                file=sys.stderr,
            )
            raise SystemExit(1) from exc
        raise
    print(f"Serving business intelligence app at http://{host}:{port}")
    server.serve_forever()


def clean_filter(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def static_target(path: str) -> Path | None:
    normalized = "/" + path.strip("/")
    index_paths = {
        "/",
        "/index",
        "/index.html",
        "/web",
        "/web/index",
        "/web/index.html",
    }
    if normalized in index_paths:
        return STATIC / "index.html"
    if normalized.startswith("/web/"):
        normalized = normalized[4:]

    target = (STATIC / normalized.lstrip("/")).resolve()
    try:
        target.relative_to(STATIC.resolve())
    except ValueError:
        return None
    return target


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


def select_company_ids(conn, naics: str | None, state: str | None, limit: int | None, offset: int = 0) -> list[int]:
    where = ["website IS NOT NULL"]
    params: list = []
    if naics:
        where.append("primary_naics LIKE ?")
        params.append(f"{naics}%")
    if state:
        where.append("state = ?")
        params.append(state.upper())
    if limit:
        rows = conn.execute(
            f"SELECT id FROM company_search WHERE {' AND '.join(where)} ORDER BY quality_score ASC LIMIT ? OFFSET ?",
            (*params, limit, offset),
        ).fetchall()
    else:
        rows = conn.execute(
            f"SELECT id FROM company_search WHERE {' AND '.join(where)} ORDER BY quality_score ASC",
            params,
        ).fetchall()
    return [int(row["id"]) for row in rows]
