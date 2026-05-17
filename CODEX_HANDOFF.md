# Codex Handoff

## Project

Local Python/SQLite business intelligence app for NAICS-targeted company data.

Path:

```text
/Users/matthewferring/Documents/Codex/2026-05-14/naics_data
```

Current active branch:

```text
feature/ai-website-extraction
```

This branch is ahead of origin and contains the AI website discovery/extraction work.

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

## Recent UI/API Additions

Server endpoints:

```text
POST /api/website-discover
POST /api/ai-extract
GET  /api/jobs/<job_id>
```

Jobs run in background threads and are tracked in memory in `business_intel/server.py`.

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

