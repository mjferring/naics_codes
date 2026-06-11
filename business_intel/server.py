from __future__ import annotations

import json
import mimetypes
import sys
import threading
import uuid
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from business_intel import api
from business_intel import dedup as dedup_module
from business_intel.pdf_export import generate_pdf_html
from business_intel.db import connect, init_db
from business_intel.sources.ai_extract import DEFAULT_MODEL as DEFAULT_AI_MODEL
from business_intel.sources.ai_extract import ai_extract_companies
from business_intel.sources.csv_import import import_csv_text
from business_intel.sources.sec_edgar import enrich_from_edgar, load_company_tickers
from business_intel.sources.spider import spider_companies
from business_intel.sources.website_discovery import DEFAULT_DISCOVERY_MODEL, discover_websites

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "web"
JOBS: dict[str, dict] = {}
JOBS_LOCK = threading.Lock()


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
        if parsed.path.startswith("/api/companies/") and parsed.path.endswith("/next"):
            try:
                company_id = int(parsed.path.rstrip("/next").rsplit("/", 1)[-1])
            except ValueError:
                self.json({"error": "invalid_company_id"}, 400)
                return
            with connect(self.db_path) as conn:
                current = conn.execute(
                    "SELECT marketing_score, quality_score FROM companies WHERE id = ?", (company_id,)
                ).fetchone()
                if not current:
                    self.json({"error": "not_found"}, 404)
                    return
                ms, qs = current["marketing_score"], current["quality_score"]
                nxt = conn.execute(
                    """
                    SELECT id FROM company_search
                    WHERE paint_unlikely = 0 AND id != ?
                      AND (marketing_score < ? OR (marketing_score = ? AND quality_score <= ?))
                    ORDER BY marketing_score DESC, quality_score DESC
                    LIMIT 1
                    """,
                    (company_id, ms, ms, qs),
                ).fetchone()
                if not nxt:
                    # wrap around to top of list
                    nxt = conn.execute(
                        "SELECT id FROM company_search WHERE paint_unlikely = 0 AND id != ? ORDER BY marketing_score DESC, quality_score DESC LIMIT 1",
                        (company_id,),
                    ).fetchone()
                self.json({"id": nxt["id"]} if nxt else {"error": "no_next"})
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
        if parsed.path == "/api/export-pdf":
            with connect(self.db_path) as conn:
                init_db(conn)
                html_bytes = generate_pdf_html(conn).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html_bytes)))
            self.end_headers()
            self.wfile.write(html_bytes)
            return
        if parsed.path == "/api/export-csv":
            try:
                with connect(self.db_path) as conn:
                    csv_bytes, filename = api.export_csv(conn, parsed.query)
            except ValueError as exc:
                self.json({"error": "invalid_query", "message": str(exc)}, 400)
                return
            safe_name = filename.replace('"', "").replace("\\", "")
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", f'attachment; filename="{safe_name}"')
            self.send_header("Content-Length", str(len(csv_bytes)))
            self.end_headers()
            self.wfile.write(csv_bytes)
            return
        if parsed.path.startswith("/api/jobs/"):
            job_id = parsed.path.rsplit("/", 1)[-1]
            with JOBS_LOCK:
                job = JOBS.get(job_id)
                payload = dict(job) if job else None
            if not payload:
                self.json({"error": "not_found"}, 404)
                return
            self.json(payload)
            return
        if parsed.path.startswith("/company/"):
            self.static("/company.html")
            return
        if parsed.path in ("/unlikely", "/unlikely.html"):
            self.static("/unlikely.html")
            return
        if parsed.path in ("/dedup", "/dedup.html"):
            self.static("/dedup.html")
            return
        if parsed.path == "/api/dedup":
            with connect(self.db_path) as conn:
                exact = dedup_module.find_exact_duplicates(conn)
                likely = dedup_module.find_likely_duplicates(conn)
            self.json({"exact": exact, "likely": likely})
            return
        self.static(parsed.path)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/api/companies":
            self.create_company()
            return
        if parsed.path == "/api/import-csv":
            self.import_csv()
            return
        if parsed.path == "/api/spider":
            self.run_spider()
            return
        if parsed.path == "/api/edgar":
            self.run_edgar()
            return
        if parsed.path == "/api/website-discover":
            self.start_website_discovery()
            return
        if parsed.path == "/api/ai-extract":
            self.start_ai_extract()
            return
        if parsed.path == "/api/dedup/merge":
            self.dedup_merge()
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
        if parsed.path.startswith("/api/candidates/"):
            try:
                candidate_id = int(parsed.path.rsplit("/", 1)[-1])
            except ValueError:
                self.send_error(400)
                return
            self.update_candidate(candidate_id)
            return
        self.send_error(404)

    def do_DELETE(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path.startswith("/api/companies/"):
            try:
                company_id = int(parsed.path.rsplit("/", 1)[-1])
            except ValueError:
                self.send_error(400)
                return
            with connect(self.db_path) as conn:
                result = dedup_module.delete_company(conn, company_id)
            self.json(result, 404 if "error" in result else 200)
            return
        self.send_error(404)

    def create_company(self) -> None:
        try:
            payload = self.read_json_payload()
            with connect(self.db_path) as conn:
                init_db(conn)
                result = api.create_company(conn, payload)
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
            self.json({"error": "invalid_request", "message": str(exc)}, 400)
            return
        self.json(result, 400 if "error" in result else 201)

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
        try:
            payload = self.read_json_payload()
            max_pages = max(int(payload.get("max_pages") or 5), 1)
            # Single-company mode: company_id bypasses the bulk selection query
            raw_company_id = payload.get("company_id")
            if raw_company_id is not None:
                company_ids = [int(raw_company_id)]
                options = {"company_ids": company_ids, "max_pages": max_pages}
            else:
                naics = clean_filter(payload.get("naics"))
                state = clean_filter(payload.get("state"))
                limit = positive_int_or_none(payload.get("limit"))
                options = {"naics": naics, "state": state, "limit": limit, "max_pages": max_pages}
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
            self.json({"error": "invalid_spider_request", "message": str(exc)}, 400)
            return

        job_id = create_job("spider", "Website spider")
        thread = threading.Thread(
            target=run_spider_job,
            args=(job_id, self.db_path, options),
            daemon=True,
        )
        thread.start()
        self.json({"job_id": job_id, "status": "running"}, 202)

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

    def start_website_discovery(self) -> None:
        try:
            payload = self.read_json_payload()
            naics = clean_filter(payload.get("naics"))
            state = clean_filter(payload.get("state"))
            limit = positive_int_or_none(payload.get("limit"))
            include_existing = bool(payload.get("include_existing", True))
            use_ai = bool(payload.get("use_ai", True))
            promote = bool(payload.get("promote", True))
            allow_insecure_tls = bool(payload.get("allow_insecure_tls", False))
            model = clean_filter(payload.get("model")) or DEFAULT_DISCOVERY_MODEL
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
            self.json({"error": "invalid_request", "message": str(exc)}, 400)
            return

        job_id = create_job("website_discovery", "Website discovery")
        thread = threading.Thread(
            target=run_website_discovery_job,
            args=(
                job_id,
                self.db_path,
                {
                    "naics": naics,
                    "state": state,
                    "limit": limit,
                    "include_existing": include_existing,
                    "use_ai": use_ai,
                    "promote": promote,
                    "allow_insecure_tls": allow_insecure_tls,
                    "model": model,
                },
            ),
            daemon=True,
        )
        thread.start()
        self.json({"job_id": job_id, "status": "running"}, 202)

    def start_ai_extract(self) -> None:
        try:
            payload = self.read_json_payload()
            naics = clean_filter(payload.get("naics"))
            state = clean_filter(payload.get("state"))
            limit = positive_int_or_none(payload.get("limit"))
            max_pages = max(int(payload.get("max_pages") or 3), 1)
            promote = bool(payload.get("promote", True))
            allow_insecure_tls = bool(payload.get("allow_insecure_tls", True))
            model = clean_filter(payload.get("model")) or DEFAULT_AI_MODEL
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
            self.json({"error": "invalid_request", "message": str(exc)}, 400)
            return

        job_id = create_job("ai_extract", "AI website extraction")
        thread = threading.Thread(
            target=run_ai_extract_job,
            args=(
                job_id,
                self.db_path,
                {
                    "naics": naics,
                    "state": state,
                    "limit": limit,
                    "max_pages": max_pages,
                    "promote": promote,
                    "allow_insecure_tls": allow_insecure_tls,
                    "model": model,
                },
            ),
            daemon=True,
        )
        thread.start()
        self.json({"job_id": job_id, "status": "running"}, 202)

    def dedup_merge(self) -> None:
        try:
            payload = self.read_json_payload()
            keep_id = int(payload.get("keep_id", 0))
            delete_ids = [int(x) for x in payload.get("delete_ids", [])]
            if not keep_id or not delete_ids:
                self.json({"error": "keep_id and delete_ids required"}, 400)
                return
            with connect(self.db_path) as conn:
                result = dedup_module.merge_companies(conn, keep_id, delete_ids)
        except (json.JSONDecodeError, ValueError) as exc:
            self.json({"error": "invalid_request", "message": str(exc)}, 400)
            return
        self.json(result, 400 if "error" in result else 200)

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

    def read_json_payload(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        return json.loads(self.rfile.read(length).decode("utf-8")) if length else {}

    def update_candidate(self, candidate_id: int) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            action = str(payload.get("action") or "")
            with connect(self.db_path) as conn:
                result = api.update_candidate(conn, candidate_id, action)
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


def positive_int_or_none(value: object) -> int | None:
    if value in (None, "", 0):
        return None
    parsed = int(value)
    return parsed if parsed > 0 else None


def now_iso() -> str:
    return datetime.utcnow().replace(microsecond=0).isoformat() + "Z"


def create_job(kind: str, label: str) -> str:
    job_id = uuid.uuid4().hex
    with JOBS_LOCK:
        JOBS[job_id] = {
            "id": job_id,
            "kind": kind,
            "label": label,
            "status": "running",
            "current": 0,
            "total": 0,
            "percent": 0,
            "message": "Starting",
            "started_at": now_iso(),
            "finished_at": None,
            "result": None,
            "error": None,
        }
    return job_id


def update_job(job_id: str, **updates) -> None:
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            return
        job.update(updates)
        total = int(job.get("total") or 0)
        current = int(job.get("current") or 0)
        job["percent"] = round(current / total * 100) if total else 0


def run_website_discovery_job(job_id: str, db_path: Path, options: dict) -> None:
    try:
        with connect(db_path) as conn:
            init_db(conn)
            company_ids = select_company_ids_for_discovery(
                conn,
                options["naics"],
                options["state"],
                options["limit"],
                options["include_existing"],
            )
            update_job(job_id, total=len(company_ids), message=f"Selected {len(company_ids)} companies")

            def progress(update: dict) -> None:
                update_job(
                    job_id,
                    current=update.get("current", 0),
                    total=update.get("total", len(company_ids)),
                    message=update.get("message") or update.get("status") or "Working",
                    latest=update,
                )

            checked, stored, promoted = discover_websites(
                conn,
                company_ids,
                search_web=True,
                use_ai=options["use_ai"],
                promote=options["promote"],
                allow_insecure_tls=options["allow_insecure_tls"],
                verbose=False,
                model=options["model"],
                search_first_ai=True,
                progress=progress,
            )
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
                    json.dumps(options),
                    checked,
                    stored,
                    f"Promoted {promoted} website candidates from browser",
                ),
            )
            conn.commit()
        update_job(
            job_id,
            status="completed",
            current=checked,
            total=checked,
            message=f"Checked {checked}, stored {stored}, promoted {promoted}",
            result={"checked": checked, "stored": stored, "promoted": promoted},
            finished_at=now_iso(),
        )
    except Exception as exc:
        update_job(job_id, status="failed", error=str(exc), message=str(exc), finished_at=now_iso())


def run_ai_extract_job(job_id: str, db_path: Path, options: dict) -> None:
    try:
        with connect(db_path) as conn:
            init_db(conn)
            company_ids = select_company_ids(conn, options["naics"], options["state"], options["limit"], run_table="ai_extraction_runs")
            update_job(job_id, total=len(company_ids), message=f"Selected {len(company_ids)} companies")

            def progress(update: dict) -> None:
                update_job(
                    job_id,
                    current=update.get("current", 0),
                    total=update.get("total", len(company_ids)),
                    message=update.get("message") or update.get("status") or "Working",
                    latest=update,
                )

            checked, pages_seen, candidates_added = ai_extract_companies(
                conn,
                company_ids,
                model=options["model"],
                max_pages=options["max_pages"],
                promote=options["promote"],
                verbose=False,
                allow_insecure_tls=options["allow_insecure_tls"],
                progress=progress,
            )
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
                    json.dumps(options),
                    pages_seen,
                    candidates_added,
                    f"AI extraction checked {checked} companies from browser",
                ),
            )
            conn.commit()
        update_job(
            job_id,
            status="completed",
            current=checked,
            total=checked,
            message=f"Checked {checked}, read {pages_seen} pages, stored {candidates_added} candidates",
            result={"checked": checked, "pages_seen": pages_seen, "candidates_added": candidates_added},
            finished_at=now_iso(),
        )
    except Exception as exc:
        update_job(job_id, status="failed", error=str(exc), message=str(exc), finished_at=now_iso())


def run_spider_job(job_id: str, db_path: Path, options: dict) -> None:
    try:
        with connect(db_path) as conn:
            init_db(conn)
            if "company_ids" in options:
                company_ids = options["company_ids"]
            else:
                company_ids = select_company_ids(conn, options["naics"], options["state"], options["limit"], run_table="spider_runs")
            update_job(job_id, total=len(company_ids), message=f"Selected {len(company_ids)} companies")

            def progress(update: dict) -> None:
                update_job(
                    job_id,
                    current=update.get("current", 0),
                    total=update.get("total", len(company_ids)),
                    message=update.get("message") or update.get("status") or "Working",
                    latest=update,
                )

            pages_seen, findings_added = spider_companies(
                conn,
                company_ids,
                max_pages=options["max_pages"],
                progress=progress,
            )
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
                    json.dumps(options),
                    pages_seen,
                    findings_added,
                    f"Spidered {len(company_ids)} companies from browser",
                ),
            )
            conn.commit()
        update_job(
            job_id,
            status="completed",
            current=len(company_ids),
            total=len(company_ids),
            message=f"Spidered {len(company_ids)} companies, {pages_seen} pages, {findings_added} findings",
            result={"companies": len(company_ids), "pages_seen": pages_seen, "findings_added": findings_added},
            finished_at=now_iso(),
        )
    except Exception as exc:
        update_job(job_id, status="failed", error=str(exc), message=str(exc), finished_at=now_iso())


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


def select_company_ids(
    conn,
    naics: str | None,
    state: str | None,
    limit: int | None,
    offset: int = 0,
    run_table: str | None = None,
) -> list[int]:
    """Select company IDs with a website.

    When *run_table* is given (e.g. ``'spider_runs'`` or ``'ai_extraction_runs'``),
    companies are ordered by the date of their most recent completed run in that
    table — oldest (or never-run) first.  This ensures each successive invocation
    advances to a fresh batch rather than re-processing the same companies.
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

    if run_table:
        # LEFT JOIN so companies never processed sort first (NULL < any date in SQLite ASC)
        base = (
            f"SELECT cs.id, MAX(r.finished_at) AS last_run"
            f" FROM company_search cs"
            f" LEFT JOIN {run_table} r ON r.company_id = cs.id AND r.status = 'completed'"
            f" {where_sql}"
            f" GROUP BY cs.id"
            f" ORDER BY last_run ASC, cs.quality_score ASC"
        )
    else:
        base = (
            f"SELECT cs.id"
            f" FROM company_search cs"
            f" {where_sql}"
            f" ORDER BY cs.quality_score ASC"
        )

    if limit:
        rows = conn.execute(f"{base} LIMIT ? OFFSET ?", (*params, limit, offset)).fetchall()
    else:
        rows = conn.execute(base, params).fetchall()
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
