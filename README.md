# US Business Intelligence Builder

A local Python/SQLite program for building a sales and marketing dataset around US companies filtered by NAICS codes.

The app is designed as an iterative data pipeline:

1. Import company records from licensed/public CSV files or API exports.
2. Enrich records through source connectors.
3. Run a company spider that keeps looking for useful sales context on company-owned pages, feeds, blogs, press pages, careers pages, and discovered social profile links.
4. Store normalized company, location, contact, web, revenue, employee, intelligence, and provenance data.
5. Score each company with a quantitative data-quality rating.
6. Review, filter, sort, and inspect the data in a local browser UI.

## Important Data Note

There is no single free public dataset that contains every US business, complete contacts, revenue, NAICS labels, websites, and sales intelligence. This project is built to support the most effective practical approach: combine licensed business lists, public datasets, web/domain enrichment, and team-owned research while preserving source provenance and quality scores.

## Quick Start

```bash
python3 -m business_intel.cli init
python3 -m business_intel.cli import-csv data/sample_companies.csv
python3 -m business_intel.cli enrich --limit 100
python3 -m business_intel.cli spider --limit 25 --max-pages 8
python3 -m business_intel.cli website-discover --state IA --include-existing --limit 25
python3 -m business_intel.cli ai-extract --limit 10 --max-pages 5
python3 -m business_intel.cli serve
```

Then open:

```text
http://127.0.0.1:8765
```

## CSV Import Format

The importer accepts these columns. Extra columns are ignored.

```text
name,naics_code,naics_title,website,phone,email,street,city,state,postal_code,country,employee_count,annual_revenue,linkedin_url,source
```

Only `name` is required. NAICS codes can be comma-separated when a company has multiple codes.

The current importer also maps the richer business-list schema into the official database:

- Company profile: `Parent Company Name`, `Company Description`, `Type of Business`, `Location Type`, `Year Established`, `Credit Score Alpha`, `Federal Contractor`, `Record Type`, and related IDs.
- Location: `Address`, `City`, `State`, `ZIP Code`, `ZIP Four`, `Carrier Route`, `Delivery Point Barcode`, `County`.
- Classification: `Primary NAICS`, `Primary NAICS Description`, `NAICS 1-6`, `Primary SIC Code`, `SIC Code 1-6`.
- Firmographics: `Location Employee Size Actual`, `Location Sales Volume Actual`, employee/sales ranges, square footage.
- Executives: `Executive First Name`, `Executive Last Name`, `Executive Title`, `Executive Gender`, plus `Executive Email`, `Executive Direct Phone`, and `Executive LinkedIn` for the primary executive or numbered executive fields.
- Expenses: any column containing `Expense` or `Expenses`.

Imported official fields are recorded in `official_field_sources`, and each import recalculates both data quality and marketing readiness scores.

You can import CSV files two ways:

- In the browser UI, use the `Import CSV` panel on the left side of the company list.
- From the command line, run `python3 -m business_intel.cli import-csv path/to/companies.csv`.

## CLI Commands

```bash
python3 -m business_intel.cli init
python3 -m business_intel.cli import-csv path/to/companies.csv
python3 -m business_intel.cli enrich --naics 541511 --state TX --limit 250
python3 -m business_intel.cli spider --naics 541511 --state TX --limit 50 --max-pages 10
python3 -m business_intel.cli website-discover --state IA --include-existing --limit 100
python3 -m business_intel.cli ai-extract --naics 541511 --state TX --limit 10 --max-pages 5
python3 -m business_intel.cli score
python3 -m business_intel.cli serve --host 127.0.0.1 --port 8765
python3 -m business_intel.cli export-csv exports/companies.csv
```

## Website Discovery

Use website discovery when imported website values are missing, stale, or clearly wrong. With `--use-ai`, the command searches the web from the company name, city, and state, then uses AI to identify the most likely official company-owned website. Results are stored in `ai_field_candidates`.

Run this before `ai-extract` when website data is suspect. `ai-extract` only reads the website already stored on the company record; it does not search for replacement websites.

Check Iowa companies that are missing websites:

```bash
python3 -m business_intel.cli website-discover --state IA --limit 100 --verbose
```

Also review companies that already have website values:

```bash
python3 -m business_intel.cli website-discover --state IA --include-existing --limit 319 --verbose
```

Use OpenAI web search and AI ranking:

```bash
export OPENAI_API_KEY=your_api_key
python3 -m business_intel.cli website-discover --state IA --include-existing --limit 319 --use-ai --verbose
```

Promote high-confidence candidates into official company records:

```bash
python3 -m business_intel.cli website-discover --state IA --include-existing --limit 319 --use-ai --promote --verbose
```

If you want the older local-search mode instead of OpenAI web search, add `--local-search-first`. If small-business websites have broken TLS certificate chains, add `--allow-insecure-tls`.

## AI Website Extraction

The optional AI extractor reviews company-owned website pages and stores source-backed candidate fields before they become official record data.

Set an API key before running it:

```bash
export OPENAI_API_KEY=your_api_key
```

Run extraction:

```bash
python3 -m business_intel.cli ai-extract --limit 10 --max-pages 5
```

By default, AI output is stored in `ai_field_candidates` for review and shown on the company profile page. To promote high-confidence, non-conflicting candidates into the official tables, pass `--promote`:

```bash
python3 -m business_intel.cli ai-extract --limit 10 --max-pages 5 --promote
```

The model defaults to `gpt-4o-mini`. Override it with `--model` or `BUSINESS_INTEL_AI_MODEL`.

## Company Spider

The spider is intentionally source-aware and repeatable. It visits each company website, follows likely sales-relevant company-owned pages, discovers RSS/Atom feeds, records social media links, classifies findings, and stores them in `company_intel`.

Finding types include:

- `buying_signal`: funding, expansion, acquisition, launch, partnership, contract clues.
- `news`: press, blog, announcements, thought leadership, RSS feed items.
- `hiring`: careers and jobs pages that can imply growth or pain points.
- `customer_signal`: case studies, customer stories, testimonials.
- `social`: discovered social profiles or post links.
- `company_page`: useful background pages.

The spider does not bypass logins, scrape private data, or pretend to be a user on social networks. For social platforms and news databases, add official API connectors or licensed data feeds where the terms allow sales intelligence use.

Each finding stores a relevance score, confidence score, URL, source URL, discovered date, optional published date, and recommended sales use.

## Recommended Data Sources

Use this project with sources that allow business prospecting under their terms:

- Licensed business databases: Data Axle, D&B Hoovers, ZoomInfo, Apollo, Clearbit, People Data Labs.
- Government/public context: Census County Business Patterns, SBA, SEC EDGAR for public companies, state business registries where permitted.
- Company-owned inputs: CRM exports, trade show lists, partner lists, newsletter signups.
- Web enrichment: company websites, social profiles, job postings, technology metadata, review sites where allowed.

## Data Quality Score

Each company receives a 0-100 score based on:

- Identity completeness: name, NAICS, website.
- Reachability: phone, email, address.
- Firmographics: employee count, revenue, LinkedIn.
- Source depth: number of distinct sources and recent observations.
- Confidence penalties: stale or low-confidence data.

The scoring logic lives in `business_intel/quality.py`.
