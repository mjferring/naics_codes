# Codex Handoff

## Project

Local Python/SQLite business intelligence app for NAICS-targeted company data.

Path:

```text
/Users/matthewferring/Documents/Codex/2026-05-14/naics_data
```

## Branches

| Branch | Status | Contents |
|---|---|---|
| `feature/ai-website-extraction` | ahead of origin | AI website discovery/extraction work |
| `feature/lead-quality-improvements` | new local branch | Lead quality + email discovery improvements (see below) |

Always push before switching machines:

```bash
git push -u origin feature/lead-quality-improvements
```

## Primary Goal

Find direct email addresses for decision makers (owner/CEO/president) at each company and produce high-quality marketing leads. General company data (phone, address, revenue, size) is also collected and scored.

## Changes in `feature/lead-quality-improvements`

### Bug Fixes
- **`website_discovery.py`**: `DEFAULT_DISCOVERY_MODEL` was `"gpt-5.4-mini"` (nonexistent). Fixed to `"gpt-4o-mini"`. Website discovery was silently failing on every run.

### Shared Constant
- **`db.py`**: `BAD_HOST_FRAGMENTS` moved here as a `frozenset`. Both `ai_extract.py` and `website_discovery.py` import from `db` instead of maintaining their own copies. The set now includes `fastline.com` and `localsearch.com` in both contexts (previously only in `ai_extract`).

### Email Discovery Improvements (Primary Goal)
- **AI extraction prompt** (`ai_extract.py`): Added explicit instruction to prioritize finding the top-level decision maker (owner/CEO/president) and their direct email on contact/team/leadership pages.
- **Crawl queue priority** (`ai_extract.py`): Links to `/contact`, `/team`, `/leadership`, `/staff`, `/people`, `/about` pages are now inserted at the *front* of the crawl queue so they are fetched before the page budget runs out.
- **Spider sitemap discovery** (`spider.py`): Before each crawl, the spider now fetches `/sitemap.xml` and parses it for contact/team/leadership URLs to seed the priority queue.
- **Spider contact-page seeding** (`spider.py`): Common contact-path guesses (`/contact`, `/about`, `/team`, etc.) are injected into the crawl queue immediately after the homepage so they are visited early.
- **Email pattern inference** (`spider.py`): Added `last.first@`, `lastfi@`, `last_first@` patterns to both `infer_email_patterns` and `strongest_pattern`. Direct match set in `best_executive_email` extended to cover `last.first`, `lastfi`, `last_first`.

### Date-Stamped Company Selection (Always-On)
Spider and AI extraction always select companies ordered by **oldest last-processed date first** (never-processed companies sort before any dated entry). This is hardwired — no flag required.

Implementation (`cli.py`, `server.py` — `select_company_ids`): a `LEFT JOIN` against `spider_runs` or `ai_extraction_runs` (whichever is relevant) on `company_id AND status = 'completed'`, then `ORDER BY MAX(finished_at) ASC, quality_score ASC`. SQLite treats `NULL` as less than any date value, so companies with no run history always come first.

Each time a run completes, `finished_at` is written to the run table. The next `--limit N` invocation skips past those and picks the next oldest batch. Over time, all companies cycle through.

### Reliability Improvements
- **OpenAI retry logic** (`ai_extract.py` — shared via `_call_openai_api`): All OpenAI API calls now retry up to 3 times with exponential backoff on 429/5xx errors. `website_discovery.py` uses the same helper.
- **Rate limiting** (`website_discovery.py`): 0.5s delay added between `verify_candidate` calls to avoid triggering rate limits on small business sites.

### New Features
- **Export CSV** (`GET /api/export-csv`): Exports filtered companies (respects all current UI filters) as a CSV with company fields + primary decision maker columns (name, title, email, phone, LinkedIn). Triggered by the new **Export CSV** button in the results bar. Sorted by marketing score descending.
- **Candidate review UI** (company profile page): AI extraction candidates now show **Approve** / **Reject** buttons. Approving a `company_field` candidate promotes the value. Approving an `executive` candidate upserts the executive record. Approving a `location` candidate inserts the address. Scores are recalculated on approval.
- **Spider background job**: `POST /api/spider` now runs in a background thread with `job_id` / polling like `website-discover` and `ai-extract`. The UI shows a live progress bar instead of hanging.
- **Spider progress callback** (`spider.py`): `spider_companies` now accepts an optional `progress` callback used by the background job thread.

## How To Run

Start server:

```bash
python3 -m business_intel.cli serve
```

If port 8765 is busy:

```bash
lsof -nP -iTCP:8765 -sTCP:LISTEN
kill <PID>
```

Or:

```bash
python3 -m business_intel.cli serve --port 8766
```

Open:

```text
http://127.0.0.1:8765
```

## Core Workflow

Website data in the imported dataset is often stale, missing, or not company-owned. Do not run `ai-extract` first when website quality is suspect.

Correct sequence:

1. Fix official website URLs.
2. Extract/improve company data from those corrected websites.

CLI:

```bash
export OPENAI_API_KEY="your_key"

python3 -m business_intel.cli website-discover \
  --state IA \
  --include-existing \
  --limit 319 \
  --use-ai \
  --promote \
  --verbose

python3 -m business_intel.cli ai-extract \
  --state IA \
  --limit 319 \
  --max-pages 5 \
  --verbose \
  --allow-insecure-tls \
  --promote
```

UI:

- `Fix Websites`: runs website discovery with OpenAI web search and progress polling.
- `Improve From Websites`: runs AI extraction from currently stored websites and progress polling.

## Important Concepts

`website-discover`:

- Uses company name, city, state, and existing website.
- With `--use-ai`, uses OpenAI web search first.
- Stores website candidates in `ai_field_candidates`.
- With `--promote`, promotes high-confidence candidates to `companies.website`.

`ai-extract`:

- Does not search for websites.
- Only crawls the current `companies.website` value.
- Skips known directory/data-broker hosts like `fastline.com`.
- Stores field candidates in `ai_field_candidates`.
- With `--promote`, promotes high-confidence non-conflicting fields.

## API Endpoints

```text
GET  /api/companies            filtered company list
GET  /api/companies/<id>       full company detail
GET  /api/stats                dashboard summary stats
GET  /api/export-csv           download filtered leads as CSV (same filters as list)
GET  /api/jobs/<job_id>        poll background job status

POST /api/import-csv           import a CSV file
POST /api/spider               run website spider (background job)
POST /api/website-discover     run website discovery (background job)
POST /api/ai-extract           run AI extraction (background job)
POST /api/edgar                run SEC EDGAR enrichment (synchronous)

PATCH /api/companies/<id>      edit a company field
PATCH /api/executives/<id>     edit an executive field
PATCH /api/candidates/<id>     approve or reject an AI extraction candidate
                               body: {"action": "approve"|"reject"}
```

All background jobs (`spider`, `website-discover`, `ai-extract`) return `{"job_id": "...", "status": "running"}`.
Poll `GET /api/jobs/<job_id>` every 1–2 seconds; `status` becomes `"completed"` or `"failed"`.
Jobs are tracked in memory in `business_intel/server.py` — restarting the server loses job history (completions are also written to `enrichment_jobs` table).

UI files changed:

```text
web/index.html
web/app.js
web/styles.css
```

The Fix Websites panel has its own State input. If blank, it falls back to the main State filter.

## Data And Known Issues

Iowa counts observed earlier:

```text
374 Iowa companies total
319 Iowa companies with website values
55 Iowa companies missing websites
```

Common crawl/error meanings:

- `Errno 8`: domain does not resolve.
- `HTTP 403`: server blocks crawler.
- `HTTP 404`: path/domain not found.
- `HTTP 429`: rate limited.
- TLS errors: use `--allow-insecure-tls` for local research workflows.

Many original websites are bad examples:

- `schema-import-test.example`: fixture data.
- `fastline.com`: directory/listing site.
- `localsearch.com`: directory/listing site.
- `dermologyacnesolution.com`: likely wrong imported data.

The project now filters obvious directories in extraction and uses website discovery to replace bad website values.

## Key Files

Backend:

```text
business_intel/server.py
business_intel/cli.py
business_intel/db.py
business_intel/api.py
business_intel/sources/website_discovery.py
business_intel/sources/ai_extract.py
business_intel/sources/spider.py
```

Frontend:

```text
web/index.html
web/app.js
web/company.html
web/company.js
web/styles.css
```

Database:

```text
data/business_intel.sqlite3
```

Ignored by Git.

## Verification Commands

```bash
python3 -m compileall business_intel
node --check web/app.js
node --check web/company.js
python3 -m business_intel.cli website-discover --help
python3 -m business_intel.cli ai-extract --help
```

## Git Notes

Initial local repo was created in this project. The active branch has many commits ahead of origin:

```bash
git status --short --branch
git log --oneline --decorate -12
```

Push when ready:

```bash
git push -u origin feature/ai-website-extraction
```

